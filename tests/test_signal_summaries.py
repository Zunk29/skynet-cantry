"""Author lifecycle tests for deterministic summaries; no models or real queues."""

from __future__ import annotations

import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from threading import Event

from signal_test_data import create_access_test_data
from test_signal_report_service import save_teaching_analysis

from skynet_llm.signal import dto
from skynet_llm.signal.catalog import AccessPolicy
from skynet_llm.signal.clock import DEMO_NOW, FrozenClock
from skynet_llm.signal.domain import SummaryRecord, WorkSessionRecord
from skynet_llm.signal.errors import AppError
from skynet_llm.signal.ports import RepositorySnapshot
from skynet_llm.signal.report_service import ReportsService
from skynet_llm.signal.summaries import SummaryService
from skynet_llm.signal.work import WorkSessionService

DAY = date(2026, 11, 28)


class SummaryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = create_access_test_data(3)
        self.repo, self.catalog = self.data.repository, self.data.catalog
        self.policy = AccessPolicy(self.repo, self.catalog)
        self.clock = FrozenClock()
        self.accounts = {a.id: a for a in self.data.accounts}
        self.supervisor = self.accounts["supervisor"]
        self.limited = self.accounts["supervisor-limited"]
        self.work = WorkSessionService(self.repo, self.catalog, self.policy, self.clock)
        self.reports = ReportsService(
            self.repo, self.catalog, self.policy, self.clock, self.data.sources
        )
        self.service = SummaryService(
            self.repo, self.policy, self.work, self.clock, self.reports
        )

    def test_two_locations_one_day_all_findings_dedup_and_exact_sources(self) -> None:
        save_teaching_analysis(self.repo, "91", "1", duplicates=True)
        save_teaching_analysis(self.repo, "92", "2")
        result = self.service.finalize_daily(self.supervisor, "1", DAY)
        assert result.daily_summary is not None
        summary = result.daily_summary
        self.assertEqual(result.status, dto.SummaryStatus.COMPLETED)
        self.assertEqual(
            (
                summary.reviewed_dialogs,
                summary.unreviewed_dialogs,
                summary.dialogues_with_findings,
            ),
            (2, 0, 2),
        )
        self.assertEqual(summary.coverage, dto.Coverage.COMPLETE)
        self.assertIn("За смену учтено диалогов: 2.", summary.summary_text or "")
        self.assertIn("Пригодных разборов: 2.", summary.summary_text or "")
        self.assertIn("выполнено в 2 из 2", summary.strengths_text or "")
        self.assertIn("недочёты в 2 из 2", summary.weaknesses_text or "")
        self.assertTrue(summary.missed_criteria)
        self.assertTrue(
            all(
                c.count == 2 and c.dialogue_ids == ["91", "92"]
                for c in summary.missed_criteria
            )
        )
        sources = self.repo.snapshot().summary_sources
        self.assertEqual(
            {s.analysis_id for s in sources.values() if s.summary_id == result.id},
            {"1", "2"},
        )
        record = self.repo.snapshot().summaries[result.id]
        self.assertEqual(record.prompt_version, "signal-summary-code-v2")
        self.assertEqual(record.model_name, "deterministic-demo")
        self.assertEqual((summary.period_start.hour, summary.period_end.hour), (21, 21))
        self.assertEqual(
            dto.SummaryJob.model_validate_json(result.model_dump_json()), result
        )

    def test_current_and_historical_analysis_summaries_use_same_public_api(
        self,
    ) -> None:
        save_teaching_analysis(self.repo, "91", "1", current=True)
        save_teaching_analysis(self.repo, "92", "2")
        result = self.service.finalize_daily(self.supervisor, "1", DAY)
        assert result.daily_summary is not None
        self.assertEqual(result.status, dto.SummaryStatus.COMPLETED)
        self.assertEqual(result.daily_summary.reviewed_dialogs, 2)
        self.assertTrue(
            all(
                c.dialogue_ids == ["91", "92"]
                for c in result.daily_summary.missed_criteria
            )
        )
        self.assertEqual(
            {s.analysis_id for s in self.repo.snapshot().summary_sources.values()},
            {"1", "2"},
        )

    def test_narrative_uses_all_previous_day_dialogues_not_current_session(
        self,
    ) -> None:
        first = save_teaching_analysis(self.repo, "91", "1")
        save_teaching_analysis(self.repo, "92", "2")
        save_teaching_analysis(self.repo, "4", "3")
        result = self.service.finalize_daily(self.supervisor, "1", DAY)
        assert result.daily_summary is not None
        summary = result.daily_summary
        self.assertIn("Пригодных разборов: 2.", summary.summary_text or "")
        self.assertNotIn("из 3", summary.strengths_text or "")
        met_ids = {
            item.id
            for item in first.report.checklist_for_display
            if item.status == "met"
        }
        met_titles = {
            criterion.title
            for criterion in first.guideline_snapshot.criteria
            if criterion.id in met_ids
        }
        self.assertTrue(
            any(f"«{title}»" in (summary.strengths_text or "") for title in met_titles)
        )
        for criterion in first.guideline_snapshot.criteria:
            if criterion.id not in met_ids:
                self.assertNotIn(f"«{criterion.title}»", summary.strengths_text or "")

    def test_no_usable_analysis_does_not_invent_strengths_or_weaknesses(self) -> None:
        result = self.service.finalize_daily(self.supervisor, "1", DAY)
        assert result.daily_summary is not None
        summary = result.daily_summary
        self.assertEqual(summary.coverage, dto.Coverage.PARTIAL)
        self.assertIn("Пригодных разборов: 0.", summary.summary_text or "")
        self.assertIn("Без пригодного разбора: 2.", summary.summary_text or "")
        self.assertIn("недостаточно", summary.strengths_text or "")
        self.assertIn("оценить нельзя", summary.weaknesses_text or "")

    def test_first_cutoff_excludes_later_visit_even_after_failed_retry(self) -> None:
        save_teaching_analysis(self.repo, "91", "1")
        save_teaching_analysis(self.repo, "92", "2")
        cutoff = datetime(2026, 11, 28, 10, tzinfo=UTC)
        self.clock = FrozenClock(cutoff)
        self.work = WorkSessionService(self.repo, self.catalog, self.policy, self.clock)
        self.reports = ReportsService(
            self.repo, self.catalog, self.policy, self.clock, self.data.sources
        )

        def fail(
            record: SummaryRecord, snap: RepositorySnapshot, now: datetime
        ) -> dto.DailySummary:
            raise RuntimeError("transient failure")

        failing = SummaryService(
            self.repo, self.policy, self.work, self.clock, self.reports, builder=fail
        )
        first = failing.finalize_daily(self.supervisor, "1", DAY)
        self.assertEqual(first.status, dto.SummaryStatus.FAILED)
        self.clock.advance(timedelta(hours=3))
        service = SummaryService(
            self.repo, self.policy, self.work, self.clock, self.reports
        )
        retry = service.finalize_daily(self.supervisor, "1", DAY)
        assert retry.daily_summary is not None
        self.assertEqual(retry.id, first.id)
        self.assertEqual(retry.status, dto.SummaryStatus.COMPLETED)
        self.assertEqual(retry.daily_summary.reviewed_dialogs, 1)
        self.assertEqual(retry.daily_summary.unreviewed_dialogs, 0)
        self.assertEqual(
            {s.analysis_id for s in self.repo.snapshot().summary_sources.values()},
            {"1"},
        )
        self.assertEqual(self.repo.snapshot().summaries[first.id].created_at, cutoff)

    def test_partial_completed_needs_review_is_used_for_coverage_not_coaching(
        self,
    ) -> None:
        save_teaching_analysis(self.repo, "91", "1")
        save_teaching_analysis(self.repo, "92", "2", review=True)
        result = self.service.finalize_daily(self.supervisor, "1", DAY)
        assert result.daily_summary is not None
        self.assertEqual(result.status, dto.SummaryStatus.COMPLETED)
        self.assertEqual(result.daily_summary.coverage, dto.Coverage.PARTIAL)
        self.assertIn(
            "Выводы относятся только к разобранным разговорам.",
            result.daily_summary.summary_text or "",
        )
        self.assertIn("выполнено в 1 из 1", result.daily_summary.strengths_text or "")
        self.assertIn("недочёты в 1 из 1", result.daily_summary.weaknesses_text or "")
        self.assertEqual(
            (
                result.daily_summary.reviewed_dialogs,
                result.daily_summary.unreviewed_dialogs,
            ),
            (1, 1),
        )
        self.assertTrue(
            all(c.dialogue_ids == ["91"] for c in result.daily_summary.missed_criteria)
        )
        self.assertEqual(
            {s.analysis_id for s in self.repo.snapshot().summary_sources.values()},
            {"1", "2"},
        )
        with self.assertRaises(AppError):
            save_teaching_analysis(self.repo, "92", "2")

    def test_late_analysis_does_not_rescan_or_mutate_published_sources(self) -> None:
        save_teaching_analysis(self.repo, "91", "1")
        first = self.service.finalize_daily(self.supervisor, "1", DAY)
        sources = self.repo.snapshot().summary_sources
        save_teaching_analysis(self.repo, "92", "2")
        replay = self.service.finalize_daily(self.supervisor, "1", DAY)
        self.assertEqual(first, replay)
        self.assertEqual(sources, self.repo.snapshot().summary_sources)
        self.assertEqual({s.analysis_id for s in sources.values()}, {"1"})
        assert replay.daily_summary is not None
        replay.daily_summary.missed_criteria.clear()
        again = self.service.finalize_daily(self.supervisor, "1", DAY)
        assert again.daily_summary is not None
        self.assertTrue(again.daily_summary.missed_criteria)

    def test_all_source_acl_redacts_profile_summary_and_blocks_finalization(
        self,
    ) -> None:
        save_teaching_analysis(self.repo, "91", "1")
        save_teaching_analysis(self.repo, "92", "2")
        with self.assertRaises(AppError) as caught:
            self.service.finalize_daily(self.limited, "1", DAY)
        self.assertEqual(caught.exception.status, 404)
        self.assertFalse(self.repo.snapshot().summaries)
        self.assertNotIn(("1", DAY), self.repo.snapshot().finalised_days)
        self.service.finalize_daily(self.supervisor, "1", DAY)
        profile = self.reports.manager_profile(
            self.limited,
            "1",
            dto.DateRangeQuery.model_validate({"from": DAY, "to": DAY}),
        )
        self.assertIsNone(profile.latest_daily_summary)
        self.assertEqual(
            profile.summary_availability, dto.SummaryAvailability.UNAVAILABLE
        )
        self.assertEqual(profile.overview.sales.new_visits.value, 1)
        with self.assertRaises(AppError):
            self.service.finalize_daily(self.limited, "1", DAY)

    def test_next_day_keeps_previous_summary_date_and_current_status_separate(
        self,
    ) -> None:
        self.service.finalize_daily(self.supervisor, "1", DAY)
        context = self.reports.work_context(self.accounts["manager-1"])
        assert context.last_published_daily_summary is not None
        self.assertEqual(context.work_date, date(2026, 11, 29))
        self.assertEqual(context.last_published_daily_summary.work_date, DAY)
        self.assertIsNone(context.current_daily_summary_status)
        self.assertEqual(
            context.last_published_daily_summary_availability,
            dto.SummaryAvailability.AVAILABLE,
        )

    def test_closing_first_session_does_not_publish_open_day_conflicts_then_seals(
        self,
    ) -> None:
        self.repo.insert(
            WorkSessionRecord(
                id="1000",
                manager_id="1",
                location_id="2",
                mobile_office_id="office-2",
                started_at=DEMO_NOW,
            )
        )
        self.work.close(self.supervisor, "101")
        self.assertFalse(self.repo.snapshot().summaries)
        with self.assertRaises(AppError) as caught:
            self.service.finalize_daily(self.supervisor, "1", date(2026, 11, 29))
        self.assertEqual(caught.exception.status, 409)
        self.assertFalse(self.repo.snapshot().summaries)
        self.assertNotIn(("1", date(2026, 11, 29)), self.repo.snapshot().finalised_days)
        self.work.close(self.supervisor, "1000")
        result = self.service.finalize_daily(self.supervisor, "1", date(2026, 11, 29))
        self.assertEqual(result.status, dto.SummaryStatus.COMPLETED)
        self.assertIn(("1", date(2026, 11, 29)), self.repo.snapshot().finalised_days)
        with self.assertRaises(AppError):
            self.work.open(self.supervisor, "dispatch-1-2026-11-29-manager-1")

    def test_concurrent_final_key_processing_replay_and_wait_outside_lock(self) -> None:
        entered, release = Event(), Event()
        repo = self.repo

        class Waiter:
            def wait_for_day(
                self, manager_id: str, value: date, cutoff: datetime, timeout: float
            ) -> bool:
                # A different thread must acquire repo.lock while M05 waits.
                with ThreadPoolExecutor(max_workers=1) as executor:
                    executor.submit(repo.snapshot).result(timeout=2)
                entered.set()
                return release.wait(2)

        service = SummaryService(
            self.repo, self.policy, self.work, self.clock, self.reports, Waiter()
        )
        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(service.finalize_daily, self.supervisor, "1", DAY)
            self.assertTrue(entered.wait(2))
            concurrent = executor.submit(
                service.finalize_daily, self.supervisor, "1", DAY
            ).result(timeout=2)
            self.assertEqual(concurrent.status, dto.SummaryStatus.PROCESSING)
            self.assertEqual(len(self.repo.snapshot().summaries), 1)
            release.set()
            completed = first.result(timeout=2)
        self.assertEqual(completed.id, concurrent.id)
        self.assertEqual(completed.status, dto.SummaryStatus.COMPLETED)

    def test_wait_cutoff_allows_accepted_late_analysis_and_zero_timeout_partial(
        self,
    ) -> None:
        calls: list[tuple[str, date, datetime, float]] = []
        repo = self.repo

        class LateWaiter:
            def wait_for_day(
                self, manager_id: str, value: date, cutoff: datetime, timeout: float
            ) -> bool:
                calls.append((manager_id, value, cutoff, timeout))
                save_teaching_analysis(repo, "91", "1")
                return True

        service = SummaryService(
            self.repo, self.policy, self.work, self.clock, self.reports, LateWaiter()
        )
        result = service.finalize_daily(self.supervisor, "1", DAY)
        assert result.daily_summary is not None
        self.assertEqual(result.daily_summary.reviewed_dialogs, 1)
        self.assertEqual(calls[0][:3], ("1", DAY, DEMO_NOW))
        self.assertLessEqual(calls[0][3], 1)
        self.assertEqual(
            {s.analysis_id for s in self.repo.snapshot().summary_sources.values()},
            {"1"},
        )

        class TimeoutWaiter:
            def wait_for_day(
                self, manager_id: str, value: date, cutoff: datetime, timeout: float
            ) -> bool:
                calls.append((manager_id, value, cutoff, timeout))
                return False

        self.work.close(self.supervisor, "103")
        service = SummaryService(
            self.repo,
            self.policy,
            self.work,
            self.clock,
            self.reports,
            TimeoutWaiter(),
            wait_timeout=0,
        )
        partial = service.finalize_daily(self.supervisor, "3", date(2026, 11, 29))
        assert partial.daily_summary is not None
        self.assertEqual(partial.status, dto.SummaryStatus.COMPLETED)
        self.assertEqual(partial.daily_summary.coverage, dto.Coverage.PARTIAL)
        self.assertEqual(partial.daily_summary.unreviewed_dialogs, 0)
        self.assertEqual(calls[-1][3], 0)

    def test_failed_retry_same_id_cutoff_safe_error_and_completed_reuse(self) -> None:
        self.work.close(self.supervisor, "103")
        calls: list[datetime] = []

        def builder(
            record: SummaryRecord, snap: RepositorySnapshot, now: datetime
        ) -> dto.DailySummary:
            calls.append(record.created_at)
            if len(calls) == 1:
                raise RuntimeError("secret provider transcript must not escape")
            assert record.manager_id is not None
            return dto.DailySummary(
                id=record.id,
                manager_id=record.manager_id,
                work_date=date(2026, 11, 29),
                period_start=record.period_start,
                period_end=record.period_end,
                completed_at=now,
                coverage=dto.Coverage.COMPLETE,
                reviewed_dialogs=0,
                unreviewed_dialogs=0,
                dialogues_with_findings=0,
                missed_criteria=[],
            )

        service = SummaryService(
            self.repo, self.policy, self.work, self.clock, self.reports, builder=builder
        )
        first = service.finalize_daily(self.supervisor, "3", date(2026, 11, 29))
        self.assertEqual(first.status, dto.SummaryStatus.FAILED)
        self.assertNotIn("secret", first.model_dump_json())
        self.assertFalse(self.repo.snapshot().summary_sources)
        context = self.reports.work_context(self.accounts["manager-3"])
        self.assertEqual(context.current_daily_summary_status, dto.SummaryStatus.FAILED)
        self.clock.advance(timedelta(seconds=5))
        retry = service.finalize_daily(self.supervisor, "3", date(2026, 11, 29))
        self.assertEqual(retry.id, first.id)
        self.assertEqual(retry.status, dto.SummaryStatus.COMPLETED)
        self.assertEqual(calls, [DEMO_NOW, DEMO_NOW])
        self.assertEqual(
            service.finalize_daily(self.supervisor, "3", date(2026, 11, 29)), retry
        )
        self.assertEqual(len(calls), 2)

    def test_weekly_closed_calendar_exact_sources_and_frozen_content(self) -> None:
        monday = date(2026, 11, 23)
        with self.assertRaises(AppError) as caught:
            self.service.finalize_weekly(self.supervisor, "1", monday)
        self.assertEqual(caught.exception.status, 409)
        with self.assertRaises(AppError) as caught:
            self.service.finalize_weekly(self.supervisor, "1", DAY)
        self.assertEqual(caught.exception.status, 400)
        save_teaching_analysis(self.repo, "4", "1")
        self.work.close(self.supervisor, "101")
        self.work.close(self.supervisor, "102")
        self.clock.advance(timedelta(days=1))
        result = self.service.finalize_weekly(self.supervisor, "1", monday)
        assert result.weekly_summary is not None
        self.assertEqual(result.status, dto.SummaryStatus.COMPLETED)
        self.assertEqual(result.weekly_summary.analysis_ids, ["1"])
        self.assertEqual(result.weekly_summary.coverage, dto.Coverage.PARTIAL)
        self.assertEqual(result.weekly_summary.overview.sales.applications.value, 3)
        self.assertEqual(
            {s.analysis_id for s in self.repo.snapshot().summary_sources.values()},
            {"1"},
        )
        self.assertEqual(
            self.service.finalize_weekly(self.supervisor, "1", monday), result
        )
        with self.assertRaises(AppError) as caught:
            self.service.finalize_weekly(self.limited, "2", monday)
        self.assertEqual(caught.exception.status, 404)

    def test_empty_first_day_and_unknown_owner_role_denials(self) -> None:
        self.work.close(self.supervisor, "104")
        empty = self.service.finalize_daily(self.supervisor, "4", date(2026, 11, 29))
        assert empty.daily_summary is not None
        self.assertEqual(empty.daily_summary.coverage, dto.Coverage.COMPLETE)
        self.assertEqual(empty.daily_summary.reviewed_dialogs, 0)
        self.assertEqual(empty.daily_summary.missed_criteria, [])
        with self.assertRaises(AppError) as caught:
            self.service.finalize_daily(self.accounts["manager-1"], "1", DAY)
        self.assertEqual(caught.exception.status, 403)
        with self.assertRaises(AppError) as caught:
            self.service.finalize_daily(self.supervisor, "999", DAY)
        self.assertEqual(caught.exception.status, 404)


if __name__ == "__main__":
    unittest.main()
