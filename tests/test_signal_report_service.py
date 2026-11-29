"""Author acceptance tests for authorized report snapshots, using teaching data."""

from __future__ import annotations

import json
import unittest
from dataclasses import replace
from datetime import date, timedelta

from signal_test_data import create_access_test_data

from skynet_llm.presentation import TxtAnalysis
from skynet_llm.signal import dto
from skynet_llm.signal.catalog import AccessPolicy, Account
from skynet_llm.signal.clock import DEMO_NOW, FrozenClock
from skynet_llm.signal.domain import (
    AnalysisFindingRecord,
    DialogueAnalysisRecord,
    DialogueRecord,
    GuidelineSnapshot,
    WorkSessionRecord,
)
from skynet_llm.signal.errors import AppError
from skynet_llm.signal.fixtures import CURRENT_DISPATCH_ID
from skynet_llm.signal.ports import (
    DialogueAttributes,
    Repository,
    RepositorySnapshot,
    Source,
)
from skynet_llm.signal.report_service import ReportsService
from skynet_llm.signal.work import WorkSessionService
from skynet_llm.viewer import VIEWER_RESOURCES


def save_teaching_analysis(
    repo: Repository,
    dialogue_id: str,
    analysis_id: str,
    *,
    review: bool = False,
    duplicates: bool = False,
    current: bool = False,
) -> DialogueAnalysisRecord:
    payload = json.loads(
        (VIEWER_RESOURCES / "examples.json").read_text(encoding="utf-8")
    )[0]["payload"]
    if current:
        payload["schema_version"] = "skynet.txt-analysis.v2"
        payload["result"]["schema_version"] = "skynet.visit-result.v5"
        count = sum(i["status"] == "met" for i in payload["checklist_for_display"])
        payload["checklist_completed_count"] = count
        payload["result"]["review"].update(
            checklist_completed_count=count,
            client_feedback=None,
            client_problems=[],
            # Historical questions include manager prompts, invalid in v5.
            questions=[],
        )
    report = TxtAnalysis.from_payload(payload)
    record = DialogueAnalysisRecord(
        id=analysis_id,
        dialogue_id=dialogue_id,
        status=dto.StoredAnalysisStatus.NEEDS_REVIEW
        if review
        else dto.StoredAnalysisStatus.COMPLETED,
        checklist_completed_count=sum(
            i.status == "met" for i in report.checklist_for_display
        ),
        report=report,
        guideline_snapshot=GuidelineSnapshot(**payload["result"]["checklist_config"]),
        model_name=report.result.model_id,
        prompt_version=report.result.prompt_version,
        created_at=DEMO_NOW,
    )
    rows = [
        i
        for i in report.checklist_for_display
        if i.status == "partial" and i.evidence_ids
    ]
    replies = {r.id: r for r in report.result.transcript.replies}
    findings = []
    for index, item in enumerate(rows + rows[:1] if duplicates else rows, 1):
        findings.append(
            AnalysisFindingRecord(
                id=f"{analysis_id}{index:02d}",
                analysis_id=analysis_id,
                kind=dto.FindingKind.MANAGER_ERROR,
                title="Учебное замечание",
                description=item.finding or "Учебное основание",
                guideline_item=item.id,
                recommendation="Уточните условия вопросом.",
                evidence_ids=tuple(item.evidence_ids),
                evidence_quotes=tuple(
                    dto.Evidence(
                        reply_id=ref,
                        role=dto.ReplyRole(replies[ref].role),
                        text=replies[ref].text,
                    )
                    for ref in item.evidence_ids
                ),
                evidence_basis=dto.EvidenceBasis.EXPLICIT_STATEMENT,
                verification_state=dto.VerificationState.UNVERIFIED,
            )
        )
    repo.save_analysis(record, findings)
    return record


class ReportServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = create_access_test_data(2, 3, 4, 5)
        self.repo, self.catalog = self.data.repository, self.data.catalog
        self.policy = AccessPolicy(self.repo, self.catalog)
        self.clock = FrozenClock()
        self.accounts = {a.id: a for a in self.data.accounts}
        self.supervisor = self.accounts["supervisor"]
        self.limited = self.accounts["supervisor-limited"]
        self.reports = ReportsService(
            self.repo, self.catalog, self.policy, self.clock, self.data.sources
        )

    def test_explicit_dispatch_formulas_evidence_and_round_trip(self) -> None:
        query = dto.DateRangeQuery(dispatch_id=CURRENT_DISPATCH_ID)
        result = self.reports.location_overview(self.supervisor, "1", query)
        self.assertEqual(result.scope.dispatch_id, "dispatch-1-2026-11-29")
        self.assertEqual(
            (
                result.sales.new_visits.value,
                result.sales.applications.value,
                result.sales.connected.value,
            ),
            (20, 3, 2),
        )
        self.assertEqual(result.sales.visit_to_application.value, 0.15)
        self.assertEqual(result.sales.application_to_connection.value, 2 / 3)
        self.assertEqual(
            (result.losses.without_application.value, result.losses.disconnected.value),
            (17, 1),
        )
        evidence = self.reports.loss_evidence(
            self.supervisor,
            dto.ScopeKind.LOCATION,
            "1",
            query,
            loss_kind=dto.LossKind.WITHOUT_APPLICATION,
        )
        self.assertEqual(len(evidence.items), 17)
        self.assertEqual(
            dto.Overview.model_validate_json(result.model_dump_json()), result
        )

    def test_default_selects_latest_authorized_dispatch_even_when_empty(self) -> None:
        result = self.reports.location_overview(self.limited, "1", dto.DateRangeQuery())
        self.assertEqual(result.scope.dispatch_id, "dispatch-5-2026-11-29")
        self.assertEqual(result.sales.new_visits.value, 0)
        self.assertEqual(result.sales.new_visits.coverage, dto.Coverage.COMPLETE)
        self.assertEqual(
            self.reports.loss_evidence(
                self.limited,
                dto.ScopeKind.LOCATION,
                "1",
                dto.DateRangeQuery(),
            ).items,
            [],
        )

        session_only = Account(
            id="session-only",
            name="Учебный доступ",
            role=dto.Role.SUPERVISOR,
            allowed_session_ids=("101",),
        )
        selected = self.reports.location_overview(
            session_only, "1", dto.DateRangeQuery()
        )
        self.assertEqual(selected.scope.dispatch_id, CURRENT_DISPATCH_ID)
        self.assertEqual(selected.sales.new_visits.value, 10)

    def test_acl_each_report_evidence_role_and_unknown_ids(self) -> None:
        for call in (
            lambda: self.reports.location_overview(
                self.limited, "2", dto.DateRangeQuery()
            ),
            lambda: self.reports.loss_evidence(
                self.limited, dto.ScopeKind.LOCATION, "2", dto.DateRangeQuery()
            ),
            lambda: self.reports.manager_profile(
                self.limited, "3", dto.DateRangeQuery()
            ),
            lambda: self.reports.location_overview(
                self.supervisor, "999", dto.DateRangeQuery()
            ),
        ):
            with self.assertRaises(AppError) as caught:
                call()
            self.assertEqual(caught.exception.status, 404)
        with self.assertRaises(AppError) as caught:
            self.reports.location_overview(
                self.accounts["manager-1"], "1", dto.DateRangeQuery()
            )
        self.assertEqual(caught.exception.status, 403)

    def test_dispatch_and_dates_conflict_wrong_location_and_moscow_period(self) -> None:
        with self.assertRaises(ValueError):
            dto.DateRangeQuery.model_validate(
                {
                    "dispatch_id": "x",
                    "from": date(2026, 11, 28),
                    "to": date(2026, 11, 29),
                }
            )
        with self.assertRaises(AppError):
            self.reports.location_overview(
                self.supervisor,
                "2",
                dto.DateRangeQuery(dispatch_id="dispatch-1-2026-11-29"),
            )
        result = self.reports.location_overview(
            self.supervisor,
            "1",
            dto.DateRangeQuery.model_validate(
                {"from": date(2026, 11, 28), "to": date(2026, 11, 28)}
            ),
        )
        self.assertIsNone(result.scope.dispatch_id)
        self.assertEqual(result.period.start.hour, 21)
        self.assertEqual(result.period.end - result.period.start, timedelta(days=1))
        self.assertEqual(result.sales.new_visits.value, 1)

    def test_disabled_billing_unknown_attributes_and_extra_attributes(self) -> None:
        sources = replace(self.data.sources, disconnections=Source(available=False))
        reports = ReportsService(
            self.repo, self.catalog, self.policy, self.clock, sources
        )
        result = reports.location_overview(
            self.supervisor, "1", dto.DateRangeQuery(dispatch_id=CURRENT_DISPATCH_ID)
        )
        self.assertIsNone(result.losses.disconnected.value)
        self.assertEqual(result.losses.without_application.value, 17)
        sources = replace(sources, attributes=Source())
        attrs = {
            "4": DialogueAttributes(dialogue_id="4", client_type=dto.ClientType.NEW)
        }
        reports = ReportsService(
            self.repo, self.catalog, self.policy, self.clock, sources, lambda: attrs
        )
        result = reports.location_overview(
            self.supervisor, "1", dto.DateRangeQuery(dispatch_id=CURRENT_DISPATCH_ID)
        )
        self.assertEqual(result.sales.new_visits.value, 1)
        self.assertEqual(result.sales.coverage.unknown_client_type, 21)
        self.assertIsNone(result.sales.visit_to_application.value)

    def test_schedule_unavailable_team_is_null_not_zero_location_falls_back(
        self,
    ) -> None:
        self.catalog.set_available(False)
        team = self.reports.team_overview(self.limited, "team-1", dto.DateRangeQuery())
        self.assertIsNone(team.team)
        self.assertEqual(team.members, [])
        self.assertEqual(team.catalog_coverage, dto.Coverage.UNAVAILABLE)
        self.assertIsNone(team.sales.new_visits.value)
        self.assertIsNone(team.sales.visit_to_application.value)
        result = self.reports.location_overview(self.limited, "1", dto.DateRangeQuery())
        self.assertIsNone(result.scope.dispatch_id)
        self.assertEqual(result.sales.new_visits.value, 21)

    def test_team_historical_assignment_acl_and_profile_counts(self) -> None:
        query = dto.DateRangeQuery.model_validate(
            {"from": date(2026, 11, 28), "to": date(2026, 11, 28)}
        )
        result = self.reports.team_overview(self.limited, "team-1", query)
        self.assertEqual({d.location_id for d in result.dispatches}, {"1"})
        self.assertEqual(result.sales.new_visits.value, 1)
        profile = self.reports.manager_profile(self.supervisor, "1", query)
        self.assertEqual((profile.location_count, profile.session_count), (2, 2))
        limited = self.reports.manager_profile(self.limited, "1", query)
        self.assertEqual((limited.location_count, limited.session_count), (1, 1))
        self.assertEqual({s.id for s in limited.work_sessions}, {"91"})

    def test_team_members_follow_visible_assignment_history_not_whole_team(
        self,
    ) -> None:
        query = dto.DateRangeQuery(dispatch_id=CURRENT_DISPATCH_ID)
        for account, expected in (
            (self.limited, {"1", "2"}),
            (
                Account(
                    id="session-only",
                    name="Учебный доступ",
                    role=dto.Role.SUPERVISOR,
                    allowed_session_ids=("101",),
                ),
                {"1"},
            ),
        ):
            result = self.reports.team_overview(account, "team-1", query)
            assert result.team is not None
            self.assertEqual({m.id for m in result.members}, expected)
            self.assertEqual({m.manager.id for m in result.team.members}, expected)
            self.assertTrue(
                all(m.valid_from == date(2026, 1, 1) for m in result.team.members)
            )
            self.assertEqual({m.scope.id for m in result.member_overviews}, expected)
            self.assertEqual([d.id for d in result.dispatches], [CURRENT_DISPATCH_ID])
            self.assertEqual(
                dto.TeamOverview.model_validate_json(result.model_dump_json()), result
            )

    def test_work_first_empty_and_no_session_are_nullable(self) -> None:
        for manager in ("3", "4"):
            result = self.reports.work_context(self.accounts[f"manager-{manager}"])
            self.assertIsNotNone(result.work_session)
            self.assertIsNone(result.latest_dialogue)
            self.assertIsNone(result.quality)
            self.assertIsNone(result.last_published_daily_summary)
        empty = self.reports.work_context(self.accounts["manager-5"])
        self.assertIsNone(empty.work_session)
        self.assertIsNone(empty.work_date)

    def test_latest_dialogue_current_session_only_with_callback_state(self) -> None:
        save_teaching_analysis(self.repo, "5", "1")
        reports = ReportsService(
            self.repo,
            self.catalog,
            self.policy,
            self.clock,
            self.data.sources,
            analysis_state=lambda _: dto.AnalysisStatus.QUEUED,
        )
        result = reports.work_context(self.accounts["manager-1"])
        assert result.latest_dialogue is not None and result.quality is not None
        self.assertEqual(result.latest_dialogue.id, "21")
        self.assertEqual(
            result.latest_dialogue.analysis_status, dto.AnalysisStatus.QUEUED
        )
        self.assertEqual(result.quality.reviewed_dialogs, 1)
        work = WorkSessionService(self.repo, self.catalog, self.policy, self.clock)
        work.close(self.supervisor, "101")
        new = WorkSessionRecord(
            id="1000",
            manager_id="1",
            location_id="1",
            mobile_office_id="office-1",
            started_at=DEMO_NOW,
        )
        self.repo.insert(new)
        result = reports.work_context(self.accounts["manager-1"])
        assert result.work_session is not None
        self.assertEqual(result.work_session.id, "1000")
        self.assertIsNone(result.latest_dialogue)
        self.assertIsNone(result.quality)

    def test_closed_context_uses_session_date_and_parallel_warning(self) -> None:
        self.repo.insert(
            WorkSessionRecord(
                id="1000",
                manager_id="1",
                location_id="1",
                mobile_office_id="office-1",
                started_at=DEMO_NOW,
            )
        )
        with self.assertLogs("skynet_llm.signal.report_service", level="WARNING"):
            context = self.reports.work_context(self.accounts["manager-1"])
        assert context.work_session is not None
        self.assertEqual(context.work_session.id, "1000")
        work = WorkSessionService(self.repo, self.catalog, self.policy, self.clock)
        work.close(self.supervisor, "1000")
        work.close(self.supervisor, "101")
        self.clock.advance(timedelta(days=2))
        closed = self.reports.work_context(self.accounts["manager-1"])
        self.assertEqual(closed.work_date, date(2026, 11, 29))

    def test_projection_callback_uses_detached_current_record(self) -> None:
        seen: list[str] = []
        original = self.reports.item

        def item(
            record: DialogueRecord, snap: RepositorySnapshot
        ) -> dto.DialogueListItem:
            seen.append(record.id)
            return original(record, snap)

        reports = ReportsService(
            self.repo,
            self.catalog,
            self.policy,
            self.clock,
            self.data.sources,
            dialogue_item=item,
        )
        reports.work_context(self.accounts["manager-2"])
        self.assertEqual(seen, ["22"])

    def test_analysis_projection_and_exact_focus_quotes(self) -> None:
        save_teaching_analysis(self.repo, "4", "1")
        result = self.reports.location_overview(
            self.supervisor, "1", dto.DateRangeQuery(dispatch_id=CURRENT_DISPATCH_ID)
        )
        self.assertEqual(result.quality.reviewed_dialogs, 1)
        assert result.focus is not None and result.focus.evidence[0].quote is not None
        quote = result.focus.evidence[0].quote
        original = {r.id: r for r in self.repo.snapshot().dialogues["4"].replies}[
            quote.reply_id
        ]
        self.assertEqual((quote.role, quote.text), (original.role, original.text))
        self.assertEqual(
            result.focus.evidence[0].verification_state,
            dto.VerificationState.UNVERIFIED,
        )

    def test_current_v2_v5_analysis_uses_public_display_projection(self) -> None:
        save_teaching_analysis(self.repo, "4", "1", current=True)
        result = self.reports.location_overview(
            self.supervisor,
            "1",
            dto.DateRangeQuery(dispatch_id=CURRENT_DISPATCH_ID),
        )
        self.assertEqual(result.quality.reviewed_dialogs, 1)
        self.assertIsNotNone(result.focus)


if __name__ == "__main__":
    unittest.main()
