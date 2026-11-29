"""Offline tests of the accepted-report boundary, without storage or HTTP."""

from __future__ import annotations

import json
import unittest
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

from skynet_llm.contracts import ChecklistConfig, Transcript
from skynet_llm.presentation import TxtAnalysis, project_checklist, visit_facts
from skynet_llm.signal.analysis import (
    DEMO_MODEL,
    DEMO_PROMPT,
    UNMATCHED_MODEL,
    AnalysisAdapter,
    LocalAnalysisAdapter,
    TeachingAnalysisAdapter,
    ValidatedAnalysisProjection,
    validate_analysis_projection,
)
from skynet_llm.signal.dto import (
    AnalysisStatus,
    Category,
    DialogueReview,
    FindingKind,
    Outcome,
    Reply,
    SourceCoverage,
    StoredAnalysisStatus,
    VerificationState,
)
from skynet_llm.signal.import_sources import (
    ParsedSegment,
    canonical_transcript,
    parse_upload,
    transcript_to_txt,
)
from skynet_llm.transport import Completion, ModelTransportError
from skynet_llm.viewer import load_examples

TIME = "2026-11-29T09:30:00Z"


def fixture(example_id: str = "long_dialog_100") -> dict[str, Any]:
    return deepcopy(
        next(item["payload"] for item in load_examples() if item["id"] == example_id)
    )


def segment_for(payload: dict[str, Any]) -> ParsedSegment:
    transcript = Transcript.model_validate(payload["result"]["transcript"])
    return parse_upload(
        "fixture.txt", transcript_to_txt(transcript).encode(), TIME
    ).segments[0]


def reproject(payload: dict[str, Any]) -> None:
    payload["visit_facts"] = visit_facts(payload["result"])
    display, flags = project_checklist(payload["result"], payload["source_coverage"])
    payload["checklist_for_display"] = display
    payload["coaching_flags"] = flags


def validate(
    payload: dict[str, Any], segment: ParsedSegment
) -> ValidatedAnalysisProjection:
    return validate_analysis_projection(
        payload,
        segment,
        visit_id=payload["result"]["visit_id"],
        shift_id=payload["result"]["shift_id"],
    )


class SignalAnalysisTests(unittest.TestCase):
    def setUp(self) -> None:
        self.adapter: AnalysisAdapter = TeachingAnalysisAdapter()

    def test_all_eight_fixtures_validated_rebound_and_metadata_demo(self) -> None:
        for example in load_examples():
            payload = example["payload"]
            segment = segment_for(payload)
            with self.subTest(example=example["id"]):
                result = self.adapter.analyze(segment, visit_id="900", shift_id="800")
                report = result.full_report
                TxtAnalysis.from_payload(result.report)
                self.assertEqual(report.result.visit_id, "900")
                self.assertEqual(report.result.shift_id, "800")
                self.assertEqual(result.metadata.model_id, DEMO_MODEL)
                self.assertEqual(result.metadata.prompt_version, DEMO_PROMPT)
                self.assertTrue(result.metadata.demo)
                self.assertEqual(
                    result.guideline_snapshot, report.result.checklist_config
                )
                self.assertEqual(
                    result.metadata.rubric_version, result.guideline_snapshot.version
                )
                self.assertEqual(
                    result.checklist_completed_count,
                    sum(row.status == "met" for row in report.checklist_for_display),
                )
                self.assertEqual(
                    canonical_transcript(report.result.transcript),
                    canonical_transcript(segment.normalized_transcript),
                )
                self.assertEqual(
                    result.metadata.source_coverage, segment.source_coverage
                )
                self.assertEqual(result.client_feedback, None)
                self.assertEqual(
                    result.status,
                    StoredAnalysisStatus.NEEDS_REVIEW
                    if report.result.status == "needs_review"
                    else StoredAnalysisStatus.COMPLETED,
                )
                audit = report.audit["teaching"]
                self.assertEqual(audit["example_id"], example["id"])
                self.assertEqual(
                    audit["original_metadata"]["prompt_version"],
                    payload["result"]["prompt_version"],
                )
                # Let the public DTO independently verify full quotes/roles/current IDs.
                DialogueReview(
                    id="900",
                    work_session_id="800",
                    occurred_at=segment.occurred_at,
                    client_type=segment.client_type,
                    category=result.category,
                    outcome=result.outcome,
                    analysis_status=AnalysisStatus(result.status.value),
                    replies=[
                        Reply.model_validate(r.model_dump()) for r in segment.replies
                    ],
                    checklist=result.checklist,
                    findings=result.findings,
                )

    def test_unknown_text_needs_review_without_hallucinated_route_or_grade(
        self,
    ) -> None:
        segment = parse_upload(
            "unknown.txt",
            "Менеджер: Новый текст.\nКлиент: Вопрос без итога.\n".encode(),
            TIME,
        ).segments[0]
        with patch(
            "skynet_llm.agent.configured_transport",
            side_effect=AssertionError("live model forbidden"),
        ):
            result = self.adapter.analyze(segment, visit_id="21", shift_id="22")
        self.assertEqual(result.status, StoredAnalysisStatus.NEEDS_REVIEW)
        self.assertEqual(result.metadata.model_id, UNMATCHED_MODEL)
        self.assertIsNone(result.full_report.result.routing)
        self.assertIsNone(result.full_report.result.review)
        self.assertFalse(result.findings)
        self.assertFalse(result.checklist.items)
        self.assertEqual(result.checklist_completed_count, 0)
        self.assertIsNone(result.category)
        self.assertEqual(result.outcome, Outcome.UNDETERMINED)
        self.assertEqual(
            result.full_report.result.transcript, segment.normalized_transcript
        )
        self.assertTrue(result.guideline_snapshot.criteria)
        self.assertFalse(result.full_report.audit["teaching"]["inference_performed"])

    def test_match_requires_entire_transcript_including_ids_roles_text_and_timing(
        self,
    ) -> None:
        segment = segment_for(fixture())
        for change in ("text", "role", "id", "timing", "truncate", "append"):
            raw = segment.normalized_transcript.model_dump()
            if change == "text":
                raw["replies"][0]["text"] += " Дополнение."
            elif change == "role":
                raw["replies"][0]["role"] = "unknown"
            elif change == "id":
                raw["replies"][0]["id"] = "R9999"
            elif change == "timing":
                raw["replies"][0].update(start_ms=0, end_ms=100)
            elif change == "truncate":
                raw["replies"] = raw["replies"][:-1]
            else:
                raw["replies"].append(
                    {"id": "R9999", "role": "visitor", "text": "Пока."}
                )
            transcript = Transcript.model_validate(raw)
            changed = replace(
                segment,
                normalized_transcript=transcript,
                transcript=transcript_to_txt(transcript),
            )
            with self.subTest(change=change):
                result = self.adapter.analyze(changed, visit_id="1", shift_id="2")
                self.assertEqual(result.metadata.model_id, UNMATCHED_MODEL)
                self.assertFalse(result.findings)

    def test_normalization_preserves_all_words_and_ids(self) -> None:
        payload = fixture()
        raw = payload["result"]["transcript"]
        for reply in raw["replies"]:
            reply["text"] = "  " + reply["text"] + "  "
        result = parse_upload(
            "one.json",
            json.dumps(
                {"sourceId": "fixture", "occurredAt": TIME, "replies": raw["replies"]}
            ).encode(),
        )
        projected = self.adapter.analyze(result.segments[0], visit_id="1", shift_id="2")
        self.assertEqual(projected.metadata.model_id, DEMO_MODEL)

    def test_unknown_rubric_version_not_replayed_as_current(self) -> None:
        segment = segment_for(fixture())
        historical = self.adapter.analyze(
            segment, visit_id="1", shift_id="2", checklist_version="consultation-3"
        )
        self.assertEqual(historical.status, StoredAnalysisStatus.NEEDS_REVIEW)
        self.assertEqual(historical.guideline_snapshot.version, "consultation-3")
        self.assertEqual(historical.metadata.model_id, UNMATCHED_MODEL)

    def test_raw_missed_suppressed_by_projection_never_becomes_finding(self) -> None:
        payload = fixture()
        item = payload["result"]["review"]["checklist"][0]
        item.update(status="missed", evidence_ids=[], finding="Действие не найдено.")
        reproject(payload)
        result = validate(payload, segment_for(payload))
        self.assertEqual(result.checklist.items[0].status, "unverifiable")
        self.assertFalse(any(f.guideline_item == item["id"] for f in result.findings))
        self.assertEqual(
            result.full_report.coaching_flags[0].coaching_state, "unverified"
        )

    def test_excerpt_suppresses_missed_but_preserves_positive_partial_quotes(
        self,
    ) -> None:
        payload = fixture()
        items = payload["result"]["review"]["checklist"]
        manager_id = next(
            r["id"]
            for r in payload["result"]["transcript"]["replies"]
            if r["role"] == "manager"
        )
        items[0].update(status="missed", evidence_ids=[manager_id])
        payload["source_coverage"] = "excerpt"
        reproject(payload)
        segment = replace(segment_for(payload), source_coverage=SourceCoverage.EXCERPT)
        result = validate(payload, segment)
        self.assertEqual(result.checklist.items[0].status, "unverifiable")
        self.assertFalse(
            any(f.guideline_item == items[0]["id"] for f in result.findings)
        )
        for finding in result.findings:
            self.assertTrue(finding.evidence)
            self.assertNotEqual(finding.evidence_basis, "absence_in_transcript")

    def test_findings_only_display_partial_missed_and_no_global_recommendations(
        self,
    ) -> None:
        payload = fixture()
        result = self.adapter.analyze(segment_for(payload), visit_id="1", shift_id="2")
        allowed = {
            row.id
            for row in result.full_report.checklist_for_display
            if row.status in {"partial", "missed"} and row.evidence_ids
        }
        manager_findings = [
            f for f in result.findings if f.kind == FindingKind.MANAGER_ERROR
        ]
        self.assertTrue(manager_findings)
        self.assertEqual({f.guideline_item for f in manager_findings}, allowed)
        self.assertTrue(all(f.recommendation is None for f in result.findings))
        index = {r.id: r for r in result.full_report.result.transcript.replies}
        for finding in result.findings:
            for quote in finding.evidence:
                self.assertEqual(quote.text, index[quote.reply_id].text)
                self.assertEqual(quote.role, index[quote.reply_id].role)
            if finding.kind == FindingKind.CLIENT_PROBLEM:
                self.assertIsNone(finding.guideline_item)
                self.assertTrue(all(q.role == "visitor" for q in finding.evidence))
            else:
                self.assertEqual(
                    finding.verification_state, VerificationState.UNVERIFIED
                )

    def test_neutral_needs_not_problems_and_manager_only_not_reported(self) -> None:
        payload = fixture()
        review = payload["result"]["review"]
        review["barriers"] = []
        visitor_id = next(
            r["id"]
            for r in payload["result"]["transcript"]["replies"]
            if r["role"] == "visitor"
        )
        manager_id = next(
            r["id"]
            for r in payload["result"]["transcript"]["replies"]
            if r["role"] == "manager"
        )
        review["needs"] = [
            {"topic": "budget", "text": "Бюджет семьи.", "evidence_ids": [visitor_id]},
            {"topic": "wifi", "text": "Нет интернета.", "evidence_ids": [manager_id]},
        ]
        reproject(payload)
        result = validate(payload, segment_for(payload))
        self.assertFalse(
            any(f.kind == FindingKind.CLIENT_PROBLEM for f in result.findings)
        )

    def test_neutral_barrier_question_is_not_a_client_problem(self) -> None:
        payload = fixture()
        review = payload["result"]["review"]
        review["needs"] = []
        barrier = deepcopy(review["barriers"][0])
        barrier.update(
            description="Посетитель спросил о тарифах.",
            visitor_ids=["R002"],
            reason_question_ids=[],
            manager_response_ids=[],
            handling_status="unverifiable",
            reaction="unexpressed",
            reaction_ids=[],
        )
        review["barriers"] = [barrier]
        reproject(payload)
        result = validate(payload, segment_for(payload))
        self.assertFalse(
            any(f.kind == FindingKind.CLIENT_PROBLEM for f in result.findings)
        )

    def test_inferred_barrier_is_unverified_without_direct_problem_statement(
        self,
    ) -> None:
        payload = fixture()
        review = payload["result"]["review"]
        review["needs"] = []
        barrier = deepcopy(review["barriers"][0])
        barrier.update(
            description="Условия зимней паузы остались невыясненными.",
            visitor_ids=["R002"],
            reason_question_ids=[],
            manager_response_ids=[],
            handling_status="unverifiable",
            reaction="unexpressed",
            reaction_ids=[],
        )
        review["barriers"] = [barrier]
        reproject(payload)
        result = validate(payload, segment_for(payload))
        problems = [f for f in result.findings if f.kind == FindingKind.CLIENT_PROBLEM]
        self.assertEqual(len(problems), 1)
        self.assertEqual(problems[0].verification_state, VerificationState.UNVERIFIED)
        for quote in (
            "А если интернет не работает?",
            "Если вдруг не работает, что делать?",
            "Мне не дорого и не трудно.",
            "Неплохой и недорогой тариф.",
        ):
            payload["result"]["transcript"]["replies"][1]["text"] = quote
            reproject(payload)
            with self.subTest(quote=quote):
                segment = replace(
                    segment_for(payload), source_coverage=SourceCoverage.COMPLETE
                )
                result = validate(payload, segment)
                problems = [
                    f for f in result.findings if f.kind == FindingKind.CLIENT_PROBLEM
                ]
                self.assertEqual(len(problems), 1)
                self.assertEqual(
                    problems[0].verification_state, VerificationState.UNVERIFIED
                )

    def test_checked_links_and_full_projection_not_model_validate_only(self) -> None:
        original = fixture()
        segment = segment_for(original)
        for change in (
            "refs",
            "quote",
            "snapshot_ids",
            "display",
            "facts",
            "foreign_transcript",
            "flow",
        ):
            payload = deepcopy(original)
            if change == "refs":
                payload["result"]["review"]["checklist"][0]["evidence_ids"] = ["R99999"]
            elif change == "quote":
                payload["result"]["review"]["decision_reason"].update(
                    relation="deferral",
                    claim="Причина",
                    visitor_ids=["R089"],
                    decision_quote="Текст другого визита.",
                )
            elif change == "snapshot_ids":
                payload["result"]["checklist_config"]["criteria"][0]["id"] = "foreign"
            elif change == "display":
                payload["checklist_for_display"][0]["status"] = "unverifiable"
            elif change == "facts":
                payload["visit_facts"]["application_state"] = "unknown"
            elif change == "foreign_transcript":
                payload["result"]["transcript"]["replies"][0]["text"] += (
                    " Другой визит."
                )
            else:
                payload["result"]["status"] = "awaiting_crm_verification"
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate(payload, segment)

    def test_malformed_report_root_and_result_raise_value_error(self) -> None:
        original = fixture()
        segment = segment_for(original)
        malformed: list[Any] = [
            {},
            {"result": None},
            {"result": [], "source_coverage": "unknown"},
            None,
            [],
            "not a report",
            1,
            True,
            {"result": "not an object"},
            {"result": 1},
            {"result": True},
            {"result": {}, "source_coverage": "unknown"},
        ]
        for payload in malformed:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                validate_analysis_projection(
                    payload,
                    segment,
                    visit_id=original["result"]["visit_id"],
                    shift_id=original["result"]["shift_id"],
                )

    def test_malformed_report_fields_and_nested_shapes_raise_value_error(self) -> None:
        original = fixture()
        segment = segment_for(original)
        malformed = []
        invalid_values: list[Any] = [None, [], 1, "bad", {}]
        for field in (
            "source_coverage",
            "checklist_for_display",
            "visit_facts",
            "audit",
        ):
            missing = deepcopy(original)
            del missing[field]
            malformed.append(missing)
            for value in invalid_values:
                if field == "audit" and value == {}:
                    continue  # Empty audit is a valid core object.
                payload = deepcopy(original)
                payload[field] = value
                malformed.append(payload)
        for field in ("transcript", "checklist_config", "routing", "review"):
            missing = deepcopy(original)
            del missing["result"][field]
            malformed.append(missing)
            for value in ([], 1, "bad", {}):
                payload = deepcopy(original)
                payload["result"][field] = value
                malformed.append(payload)
        for index, payload in enumerate(malformed):
            with self.subTest(case=index), self.assertRaises(ValueError):
                validate(payload, segment)
        self.assertEqual(
            validate(original, segment).full_report.result.status, "reviewed"
        )

    def test_expected_identity_snapshot_versions_and_coverage(self) -> None:
        payload = fixture()
        segment = segment_for(payload)
        config = deepcopy(payload["result"]["checklist_config"])
        config["criteria"][0]["title"] = "Другой снимок"
        for extra in (
            {"visit_id": "foreign"},
            {"shift_id": "foreign"},
            {"expected_snapshot": ChecklistConfig.model_validate(config)},
            {"expected_model_id": "foreign"},
            {"expected_prompt_version": "foreign"},
        ):
            arguments = {
                "visit_id": payload["result"]["visit_id"],
                "shift_id": payload["result"]["shift_id"],
                **extra,
            }
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                validate_analysis_projection(payload, segment, **arguments)
        with self.assertRaises(ValueError):
            validate(payload, replace(segment, source_coverage=SourceCoverage.EXCERPT))

    def test_classification_from_verified_route_not_client_type(self) -> None:
        for example_id, expected in (
            ("confirmed", (Category.GRAY, Outcome.OTHER)),
            ("long_dialog_100", (Category.GRAY, Outcome.OTHER)),
        ):
            segment = segment_for(fixture(example_id))
            result = self.adapter.analyze(segment, visit_id="1", shift_id="2")
            self.assertEqual((result.category, result.outcome), expected)
            self.assertEqual(segment.client_type, "unknown")
        payload = fixture()
        payload["result"]["routing"]["decision"]["outcome"] = "declined"
        payload["result"]["review"]["decision_reason"] = {
            "relation": "not_explicit",
            "claim": None,
            "visitor_ids": [],
            "decision_quote": None,
        }
        reproject(payload)
        result = validate(payload, segment_for(payload))
        self.assertEqual(
            (result.category, result.outcome),
            (Category.RED, Outcome.APPLICATION_DECLINED),
        )
        explicit = replace(
            segment_for(payload), category=Category.GRAY, outcome=Outcome.OTHER
        )
        self.assertEqual(validate(payload, explicit).outcome, Outcome.OTHER)
        payload["result"]["routing"]["decision"] = {
            "status": "submitted",
            "evidence_ids": ["R090"],
            "application_reference": None,
        }
        payload["result"]["review"] = None
        payload["result"]["status"] = "awaiting_crm_verification"
        reproject(payload)
        result = validate(payload, segment_for(payload))
        self.assertEqual(
            (result.category, result.outcome),
            (Category.GREEN, Outcome.APPLICATION_CREATED),
        )
        self.assertEqual(result.status, StoredAnalysisStatus.COMPLETED)

    def test_local_adapter_requires_injection_uses_tempfile_and_core(self) -> None:
        payload = fixture("confirmed")
        routing = {
            "off_topic_segments": [],
            "decision": {
                "status": "submitted",
                "evidence_ids": ["R002"],
                "application_reference": None,
            },
        }

        class Transport:
            model_id = "injected-model"

            def complete(self, instructions: str, data: dict[str, Any]) -> Completion:
                if "checklist_config" in data:
                    items = [
                        {
                            "id": item["id"],
                            "status": "met",
                            "finding": "Учебная оценка",
                            "evidence_ids": ["R001"],
                        }
                        for item in data["checklist_config"]["criteria"]
                    ]
                    return Completion(
                        json.dumps(
                            {
                                "checklist": items,
                                "checklist_completed_count": len(items),
                            }
                        ),
                        {},
                    )
                return Completion(json.dumps(routing), {})

        segment = segment_for(payload)
        paths: list[Path] = []
        from skynet_llm.agent import analyze_txt

        def recording(path: Path, **kwargs: Any) -> dict[str, Any]:
            paths.append(path)
            self.assertTrue(path.is_file())
            return analyze_txt(path, **kwargs)

        with patch("skynet_llm.signal.analysis.analyze_txt", side_effect=recording):
            result = LocalAnalysisAdapter(Transport()).analyze(
                segment, visit_id="4", shift_id="5"
            )
        self.assertEqual(result.status, StoredAnalysisStatus.COMPLETED)
        self.assertEqual(result.full_report.result.status, "reviewed")
        self.assertEqual(result.full_report.schema_version, "skynet.txt-analysis.v2")
        self.assertFalse(result.metadata.demo)
        self.assertEqual(result.metadata.model_id, "injected-model")
        self.assertFalse(paths[0].exists())
        self.assertFalse(result.findings)
        self.assertEqual(result.checklist_completed_count, len(result.checklist.items))
        with patch("skynet_llm.signal.analysis.analyze_txt", wraps=analyze_txt) as core:
            tagged = replace(
                segment, category=Category.GREEN, outcome=Outcome.APPLICATION_CREATED
            )
            projected = LocalAnalysisAdapter(Transport()).analyze(
                tagged, visit_id="4", shift_id="5"
            )
            self.assertEqual(core.call_args.kwargs["category"], Category.GREEN)
            self.assertEqual(projected.full_report.category, "green")
        with self.assertRaises(TypeError):
            LocalAnalysisAdapter()  # type: ignore[call-arg]
        with self.assertRaises(ValueError):
            LocalAnalysisAdapter(None)  # type: ignore[arg-type]

    def test_local_adapter_transport_failure_is_not_a_manager_grade(self) -> None:
        class Failing:
            model_id = "explicit-failing-model"

            def complete(self, instructions: str, data: dict[str, Any]) -> Completion:
                raise ModelTransportError("offline")

        segment = parse_upload(
            "new.txt", "Менеджер: Новый вопрос.\nКлиент: Ответ.\n".encode(), TIME
        ).segments[0]
        result = LocalAnalysisAdapter(Failing()).analyze(
            segment, visit_id="1", shift_id="2"
        )
        self.assertEqual(result.status, StoredAnalysisStatus.NEEDS_REVIEW)
        self.assertFalse(result.findings)
        self.assertFalse(result.checklist.items)


if __name__ == "__main__":
    unittest.main()
