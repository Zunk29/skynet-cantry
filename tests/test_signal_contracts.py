"""M01: static OpenAPI, real JSON fixtures, DTO boundaries and semantic invariants."""

from __future__ import annotations

import copy
import json
import runpy
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml
from jsonschema import Draft202012Validator, FormatChecker
from openapi_spec_validator import validate
from pydantic import TypeAdapter, ValidationError

from skynet_llm.signal import dto

ROOT = Path(__file__).resolve().parents[1]
CONTRACTS = ROOT / "contracts"
EXAMPLES = CONTRACTS / "examples"


def example(name: str) -> dict:
    return json.loads((EXAMPLES / name).read_text(encoding="utf-8"))


class SignalContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.spec = yaml.safe_load((CONTRACTS / "openapi.yaml").read_text())
        cls.schemas = cls.spec["components"]["schemas"]

    def schema_validator(self, name: str) -> Draft202012Validator:
        return Draft202012Validator(
            {
                "$ref": f"#/components/schemas/{name}",
                "components": {"schemas": self.schemas},
            },
            format_checker=FormatChecker(),
        )

    def test_openapi_31_valid_and_all_references_resolve_locally(self) -> None:
        self.assertEqual(self.spec["openapi"], "3.1.0")
        self.assertEqual(self.spec["servers"], [{"url": "/api/v2"}])
        validate(self.spec)
        for schema in self.schemas.values():
            Draft202012Validator.check_schema(schema)

        def walk(value: object) -> None:
            if isinstance(value, dict):
                if "$ref" in value:
                    ref = value["$ref"]
                    self.assertTrue(ref.startswith("#/"))
                    target = self.spec
                    for part in ref[2:].split("/"):
                        target = target[part]
                for item in value.values():
                    walk(item)
            elif isinstance(value, list):
                for item in value:
                    walk(item)

        walk(self.spec)

    def test_static_schemas_exactly_match_pydantic(self) -> None:
        build = runpy.run_path(str(CONTRACTS / "build_openapi.py"))["schemas"]
        self.assertEqual(self.schemas, build())

    def test_all_example_files_validate_both_layers_and_round_trip(self) -> None:
        manifest = example("manifest.json")
        self.assertEqual(
            set(manifest),
            {path.name for path in EXAMPLES.glob("*.json")} - {"manifest.json"},
        )
        for filename, model_name in manifest.items():
            with self.subTest(filename=filename):
                payload = example(filename)
                validator = self.schema_validator(model_name)
                validator.validate(payload)
                model = getattr(dto, model_name).model_validate(payload)
                dumped = model.model_dump(mode="json", by_alias=True)
                validator.validate(dumped)
                self.assertEqual(
                    model,
                    type(model).model_validate_json(
                        model.model_dump_json(by_alias=True)
                    ),
                )
                self.assertNotIn("work_session_id", dumped)

    def test_all_public_objects_forbid_extras_and_no_any_payloads(self) -> None:
        for name, schema in self.schemas.items():
            with self.subTest(name=name):
                if schema.get("type") == "object":
                    self.assertIs(schema["additionalProperties"], False)
                for value in schema.get("properties", {}).values():
                    self.assertTrue(value)
        with self.assertRaises(ValidationError):
            dto.DemoSessionRequest(accountId="supervisor", role="supervisor")
        with self.assertRaises(ValidationError):
            dto.Location(id="1", name="Учебный пункт", district=None, secret="x")

    def test_bigint_and_opaque_ids_are_strict_strings_in_python_and_json(self) -> None:
        adapter = TypeAdapter(dto.BigIntId)
        self.assertEqual(
            adapter.validate_python("9223372036854775807"), "9223372036854775807"
        )
        for invalid in (1, 1.0, True, "", "0", "-1", "1.5", "1e3", "01"):
            with self.subTest(invalid=invalid), self.assertRaises(ValidationError):
                adapter.validate_python(invalid)
        for value in (23, 23.0, True):
            payload = {"id": value, "name": "Учебный пункт", "district": None}
            with self.assertRaises(ValidationError):
                dto.Location.model_validate(payload)
            self.assertFalse(self.schema_validator("Location").is_valid(payload))
        with self.assertRaises(ValidationError):
            dto.DemoSessionRequest(accountId=1)
        with self.assertRaises(ValidationError):
            dto.Assignment(id="a", dispatchId="d", managerId="1", workSessionIds=[402])

    def test_snake_case_construction_and_camel_case_wire(self) -> None:
        value = dto.DemoSessionRequest(account_id="manager-1")
        self.assertEqual(
            value.model_dump(by_alias=True),
            {"accountId": "manager-1", "password": None},
        )
        self.assertEqual(value.account_id, "manager-1")
        self.assertEqual(dto.Me.model_validate(example("me.json")).manager_id, "1")

    def test_explicit_nulls_and_required_nullable_are_not_zero_or_missing(self) -> None:
        first = dto.WorkContext.model_validate(example("work-first-day.json"))
        self.assertIsNone(first.quality)
        self.assertIsNone(first.work_session)
        location = example("locations.json")["items"][0]
        self.assertIsNone(dto.Location.model_validate(location).district)
        del location["district"]
        with self.assertRaises(ValidationError):
            dto.Location.model_validate(location)
        self.assertFalse(self.schema_validator("Location").is_valid(location))
        unknown = dto.Metric(value=None, coverage="unavailable", reasonCode="no_source")
        self.assertIsNone(unknown.model_dump(mode="json", by_alias=True)["value"])
        with self.assertRaises(ValidationError):
            dto.Metric(value=0, coverage="unavailable")
        self.assertEqual(dto.Metric(value=0, coverage="complete").value, 0)

    def test_metric_conversions_zero_partial_and_range(self) -> None:
        self.assertIsNone(
            dto.Metric(
                value=None, coverage="complete", numerator=0, denominator=0
            ).value
        )
        self.assertIsNone(
            dto.Metric(
                value=None, coverage="partial", numerator=2, denominator=20
            ).value
        )
        for kwargs in (
            dict(value=0, coverage="complete", numerator=0, denominator=0),
            dict(value=0.1, coverage="partial", numerator=2, denominator=20),
            dict(value=0.2, coverage="complete", numerator=2, denominator=20),
            dict(value=2, coverage="complete", numerator=2, denominator=1),
            dict(value=1, coverage="complete", numerator=1),
            dict(value=-1, coverage="complete"),
            dict(value=float("nan"), coverage="complete"),
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValidationError):
                dto.Metric(**kwargs)

    def test_20_3_2_base_loss_columns_and_unavailable_billing(self) -> None:
        full = dto.Overview.model_validate(example("overview-20-3-2.json"))
        missing = dto.Overview.model_validate(
            example("overview-billing-unavailable.json")
        )
        self.assertEqual(full.sales.visit_to_application.value, 3 / 20)
        self.assertEqual(full.sales.application_to_connection.value, 2 / 3)
        self.assertEqual(full.losses.without_application.value, 17)
        self.assertEqual(full.losses.disconnected.value, 1)
        self.assertEqual(full.existing_client_topics.total.value, 2)
        for column in ("without_application", "disconnected"):
            self.assertEqual(
                sum(getattr(row, column).value for row in full.losses.rows),
                getattr(full.losses, column).value,
            )
        self.assertIsNone(missing.losses.disconnected.value)
        self.assertIsNone(missing.sales.connected.value)
        self.assertIsNone(missing.sales.application_to_connection.value)
        self.assertEqual(missing.losses.without_application.value, 17)
        self.assertEqual(missing.sales.visit_to_application.value, 0.15)

    def test_sales_conversions_require_bounded_complete_known_base(self) -> None:
        original = example("overview-20-3-2.json")
        invalid_metrics = [
            {"value": 0.15, "coverage": "complete"},
            {"value": 42, "coverage": "complete"},
            {"value": 0.15, "coverage": "partial"},
            {"value": None, "coverage": "unavailable"},
            {"value": 42, "coverage": "complete", "numerator": 3, "denominator": 20},
            {"value": 0.15, "coverage": "partial", "numerator": 3, "denominator": 20},
            {
                "value": 0.15,
                "coverage": "unavailable",
                "numerator": 3,
                "denominator": 20,
            },
            {
                "value": 0.15,
                "coverage": "complete",
                "numerator": None,
                "denominator": None,
            },
            {"value": 0, "coverage": "complete", "numerator": 0, "denominator": 0},
            {"value": None, "coverage": "partial", "numerator": 3, "denominator": None},
        ]
        for field in ("visitToApplication", "applicationToConnection"):
            for invalid in invalid_metrics:
                with self.subTest(field=field, metric=invalid):
                    overview = copy.deepcopy(original)
                    overview["sales"][field] = invalid
                    with self.assertRaises(ValidationError):
                        dto.Sales.model_validate(overview["sales"])
                    with self.assertRaises(ValidationError):
                        dto.Overview.model_validate(overview)
                    self.assertFalse(
                        self.schema_validator("Sales").is_valid(overview["sales"])
                    )
                    self.assertFalse(
                        self.schema_validator("Overview").is_valid(overview)
                    )

        # Count metrics retain partial confirmed values; only conversions are null.
        partial = example("sales-partial.json")
        sales = dto.Sales.model_validate(partial)
        self.schema_validator("Sales").validate(partial)
        self.assertEqual(sales.new_visits.value, 20)
        self.assertEqual(sales.applications.value, 3)
        self.assertIsNone(sales.visit_to_application.value)
        self.assertIsNone(sales.application_to_connection.value)
        for field in ("visitToApplication", "applicationToConnection"):
            sales_payload = copy.deepcopy(original["sales"])
            sales_payload[field] = {
                "value": None,
                "coverage": "complete",
                "numerator": 0,
                "denominator": 0,
            }
            dto.Sales.model_validate(sales_payload)
            self.schema_validator("Sales").validate(sales_payload)

    def test_overview_examples_match_dispatch_sessions_and_quality_base(self) -> None:
        dispatch = dto.DispatchList.model_validate(example("dispatches.json")).items[0]
        assignments = dto.AssignmentList.model_validate(
            example("assignments.json")
        ).items
        sessions = dto.WorkSessionList.model_validate(
            example("work-sessions.json")
        ).items
        midnight = datetime.combine(
            dispatch.work_date, datetime.min.time(), ZoneInfo("Europe/Moscow")
        )
        for filename in ("overview-20-3-2.json", "overview-billing-unavailable.json"):
            with self.subTest(filename=filename):
                overview = dto.Overview.model_validate(example(filename))
                self.assertEqual(overview.scope.dispatch_id, dispatch.id)
                self.assertEqual(overview.scope.id, dispatch.location_id)
                self.assertEqual(overview.period.start, midnight)
                self.assertEqual(overview.period.end, midnight + timedelta(days=1))
                for session in sessions:
                    self.assertEqual(session.dispatch_id, dispatch.id)
                    self.assertEqual(session.location_id, dispatch.location_id)
                    self.assertEqual(
                        session.mobile_office_id, dispatch.mobile_office_id
                    )
                    self.assertTrue(
                        overview.period.start
                        <= session.started_at
                        < overview.period.end
                    )
                    self.assertTrue(
                        any(
                            assignment.id == session.assignment_id
                            and assignment.dispatch_id == dispatch.id
                            and assignment.manager_id == session.manager_id
                            and session.id in assignment.work_session_ids
                            for assignment in assignments
                        )
                    )
                quality = overview.quality
                self.assertEqual(sum(row.met for row in quality.criteria), quality.met)
                self.assertEqual(
                    sum(row.evaluated for row in quality.criteria), quality.evaluated
                )
                self.assertEqual(quality.ratio, quality.met / quality.evaluated)
                self.assertEqual(
                    len({(row.rubric_version, row.id) for row in quality.criteria}),
                    len(quality.criteria),
                )
                for row in quality.criteria:
                    self.assertIn(row.rubric_version, quality.rubric_versions)
                    self.assertLessEqual(row.met, row.evaluated)
                    self.assertLessEqual(row.evaluated, quality.reviewed_dialogs)
                for name in ("review.json", "review-not-analyzed.json"):
                    review = dto.DialogueReview.model_validate(example(name))
                    self.assertIn(
                        review.work_session_id, {session.id for session in sessions}
                    )
                    self.assertTrue(
                        overview.period.start
                        <= review.occurred_at
                        < overview.period.end
                    )
                    self.assertLessEqual(review.occurred_at, overview.as_of)
        full = dto.Overview.model_validate(example("overview-20-3-2.json"))
        missing = dto.Overview.model_validate(
            example("overview-billing-unavailable.json")
        )
        self.assertEqual(full.period, missing.period)
        self.assertEqual(full.quality, missing.quality)
        self.assertEqual(full.scope, missing.scope)
        self.assertEqual(full.as_of, missing.as_of)

    def test_category_outcome_database_matrix(self) -> None:
        payload = example("review-not-analyzed.json")
        allowed = {
            "green": {"application_created"},
            "gray": {"other"},
            "red": {"application_declined", "contract_termination"},
            None: set(),
        }
        for category, valid in allowed.items():
            for outcome in dto.Outcome:
                data = {**payload, "category": category, "outcome": outcome}
                if outcome == dto.Outcome.UNDETERMINED or outcome in valid:
                    dto.DialogueReview.model_validate(data)
                else:
                    with self.assertRaises(ValidationError):
                        dto.DialogueReview.model_validate(data)
        with self.assertRaises(ValidationError):
            dto.DialogueReview.model_validate({**payload, "outcome": "thinking"})

    def test_evidence_exact_full_reply_current_dialogue_and_unique_ids(self) -> None:
        valid = example("review.json")
        for field, bad in (
            ("replyId", "R999"),
            ("role", "manager"),
            ("text", "дорого"),
        ):
            payload = copy.deepcopy(valid)
            payload["findings"][1]["evidence"][0][field] = bad
            with self.subTest(field=field), self.assertRaises(ValidationError):
                dto.DialogueReview.model_validate(payload)
        payload = copy.deepcopy(valid)
        payload["replies"].append(payload["replies"][0])
        with self.assertRaises(ValidationError):
            dto.DialogueReview.model_validate(payload)
        payload = copy.deepcopy(valid)
        payload["checklist"]["sourceCoverage"] = "excerpt"
        with self.assertRaises(ValidationError):
            dto.DialogueReview.model_validate(payload)
        payload = copy.deepcopy(valid)
        payload["findings"][1]["guidelineItem"] = "explain_price"
        with self.assertRaises(ValidationError):
            dto.DialogueReview.model_validate(payload)

    def test_statuses_do_not_mix_and_absent_analysis_has_no_findings(self) -> None:
        self.assertEqual(set(dto.StoredAnalysisStatus), {"completed", "needs_review"})
        self.assertNotIn("partial", set(dto.SummaryStatus))
        self.assertNotIn("needs_review", set(dto.ImportStatus))
        payload = example("review.json")
        payload["analysisStatus"] = "queued"
        with self.assertRaises(ValidationError):
            dto.DialogueReview.model_validate(payload)
        payload = example("summary-failed.json")
        payload["errorMessage"] = None
        with self.assertRaises(ValidationError):
            dto.SummaryJob.model_validate(payload)
        payload = example("summary-pending.json")
        payload["status"] = "completed"
        with self.assertRaises(ValidationError):
            dto.SummaryJob.model_validate(payload)
        payload = example("summary-pending.json")
        payload["locationId"] = "23"
        with self.assertRaises(ValidationError):
            dto.SummaryJob.model_validate(payload)

    def test_timestamp_offsets_and_filter_invariants(self) -> None:
        payload = example("review-not-analyzed.json")
        payload["occurredAt"] = "2026-11-29T07:40:00"
        with self.assertRaises(ValidationError):
            dto.DialogueReview.model_validate(payload)
        self.assertFalse(self.schema_validator("DialogueReview").is_valid(payload))
        for data in (
            {"from": "2026-11-29"},
            {"from": "2026-11-29", "to": "2026-11-28"},
            {"dispatchId": "d1", "from": "2026-11-28", "to": "2026-11-29"},
            {"asOf": "2026-11-29T12:00:00+03:00"},
        ):
            with self.subTest(data=data), self.assertRaises(ValidationError):
                dto.DateRangeQuery.model_validate(data)
        dto.DateRangeQuery.model_validate({"from": "2026-11-29", "to": "2026-11-29"})
        session = example("work-sessions.json")["items"][0]
        session["endedAt"] = "2026-11-29T06:59:59Z"
        with self.assertRaises(ValidationError):
            dto.WorkSessionListItem.model_validate(session)

    def test_quality_bounds_counting_and_unknown_rule(self) -> None:
        quality = example("overview-20-3-2.json")["quality"]
        for ratio in (0.44, 0.45, 0.70):
            dto.Quality.model_validate(
                {**quality, "met": round(100 * ratio), "evaluated": 100, "ratio": ratio}
            )
        dto.Quality.model_validate(
            {**quality, "ratio": None, "reasonCode": "unmapped_rubric"}
        )
        with self.assertRaises(ValidationError):
            dto.Quality.model_validate({**quality, "evaluated": 0})
        with self.assertRaises(ValidationError):
            dto.Quality.model_validate({**quality, "ratio": 1.1})

    def test_summary_availability_never_exposes_forbidden_content(self) -> None:
        context = example("work-previous-summary.json")
        summary = context["lastPublishedDailySummary"]
        del context["lastPublishedDailySummaryAvailability"]
        self.assertEqual(
            dto.WorkContext.model_validate(
                context
            ).last_published_daily_summary_availability,
            "available",
        )
        context["lastPublishedDailySummaryAvailability"] = "unavailable"
        with self.assertRaises(ValidationError):
            dto.WorkContext.model_validate(context)
        profile = {
            "manager": {"id": "7", "name": "Учебный менеджер 7", "isActive": True},
            "overview": example("overview-20-3-2.json"),
            "locationCount": 1,
            "sessionCount": 1,
            "workSessions": example("work-sessions.json")["items"],
            "latestDailySummary": None,
            "summaryAvailability": "unavailable",
            "summaryCoverage": "unavailable",
            "summaryReasonCode": "summary_sources_forbidden",
        }
        dto.ManagerProfile.model_validate(profile)
        self.schema_validator("ManagerProfile").validate(profile)
        profile["latestDailySummary"] = summary
        with self.assertRaises(ValidationError):
            dto.ManagerProfile.model_validate(profile)

    def test_summary_completed_can_be_partial_and_owner_is_exclusive(self) -> None:
        summary = example("work-previous-summary.json")["lastPublishedDailySummary"]
        job = {
            "id": summary["id"],
            "type": "manager_daily",
            "managerId": summary["managerId"],
            "locationId": None,
            "periodStart": summary["periodStart"],
            "periodEnd": summary["periodEnd"],
            "status": "completed",
            "completedAt": summary["completedAt"],
            "dailySummary": summary,
            "weeklySummary": None,
            "errorMessage": None,
        }
        completed = dto.SummaryJob.model_validate(job)
        self.assertEqual(completed.status, "completed")
        self.assertEqual(completed.daily_summary.coverage, "partial")
        self.schema_validator("SummaryJob").validate(job)
        invalid = copy.deepcopy(summary)
        invalid["coverage"] = "complete"
        with self.assertRaises(ValidationError):
            dto.DailySummary.model_validate(invalid)
        invalid = copy.deepcopy(summary["missedCriteria"][0])
        invalid["dialogueIds"].append("188")
        with self.assertRaises(ValidationError):
            dto.MissedCriterion.model_validate(invalid)

    def test_catalogue_intervals_import_counts_and_team_shape(self) -> None:
        member = {
            "manager": {"id": "1", "name": "Учебный менеджер 1", "isActive": True},
            "validFrom": "2026-11-01",
            "validTo": None,
        }
        team = {"id": "team-1", "name": "Учебная команда 1", "members": [member]}
        dto.Team.model_validate(team)
        self.schema_validator("Team").validate(team)
        member["validTo"] = "2026-10-31"
        with self.assertRaises(ValidationError):
            dto.TeamMember.model_validate(member)
        job = example("import-partial.json")
        job["completedSegments"] = 2
        with self.assertRaises(ValidationError):
            dto.ImportJob.model_validate(job)
        reply = {"id": "R001", "role": "visitor", "text": "Да", "startMs": 0}
        with self.assertRaises(ValidationError):
            dto.Reply.model_validate(reply)
        with self.assertRaises(ValidationError):
            dto.PageQuery(limit=101)

    def test_route_coverage_and_cookie_auth(self) -> None:
        paths = self.spec["paths"]
        required = {
            ("/demo/accounts", "get"),
            ("/demo/session", "post"),
            ("/login", "post"),
            ("/runtime/managers/{id}/password", "post"),
            ("/runtime/managers/{id}/deactivate", "post"),
            ("/me", "get"),
            ("/me/work", "get"),
            ("/me/work-sessions/{id}/dialogues", "get"),
            ("/locations", "get"),
            ("/locations/{id}/dispatches", "get"),
            ("/locations/{id}/overview", "get"),
            ("/teams", "get"),
            ("/teams/{id}/overview", "get"),
            ("/managers/{id}/profile", "get"),
            ("/work-sessions", "get"),
            ("/work-sessions", "post"),
            ("/assignments", "get"),
            ("/work-sessions/{id}/close", "post"),
            ("/work-sessions/{id}/dialogues", "get"),
            ("/dialogues/{id}/review", "get"),
            ("/locations/{id}/losses/evidence", "get"),
            ("/teams/{id}/losses/evidence", "get"),
            ("/imports", "post"),
            ("/imports/{id}", "get"),
            ("/imports/{id}/retry", "post"),
            ("/managers/{id}/daily-summaries/{date}/finalize", "post"),
            ("/locations/{id}/weekly-summaries/{weekStart}/finalize", "post"),
        }
        self.assertTrue(
            required <= {(path, method) for path in paths for method in paths[path]}
        )
        self.assertEqual(self.spec["security"], [{"SignalSession": []}])
        self.assertEqual(
            self.spec["components"]["securitySchemes"]["SignalSession"],
            {"type": "apiKey", "in": "cookie", "name": "signal_session"},
        )
        ids = []
        for path, methods in paths.items():
            for operation in methods.values():
                ids.append(operation["operationId"])
                if path.startswith("/demo/") or path == "/login":
                    self.assertEqual(operation["security"], [])
                else:
                    self.assertIn("401", operation["responses"])
                    if operation["x-roles"] != ["manager", "supervisor"]:
                        self.assertIn("403", operation["responses"])
        self.assertEqual(len(ids), len(set(ids)))
        self.assertIn("429", paths["/login"]["post"]["responses"])
        self.assertIn("503", paths["/imports"]["post"]["responses"])
        self.assertIn("202", paths["/imports"]["post"]["responses"])
        self.assertIn(
            "multipart/form-data", paths["/imports"]["post"]["requestBody"]["content"]
        )


if __name__ == "__main__":
    unittest.main()
