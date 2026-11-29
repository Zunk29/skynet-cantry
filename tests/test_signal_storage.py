"""Storage invariants, rejected writes, immutable publication and rollback."""

import unittest
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import date, timedelta

from pydantic import ValidationError

from skynet_llm.presentation import TxtAnalysis
from skynet_llm.signal import dto
from skynet_llm.signal.clock import DEMO_NOW, MOSCOW, day_bounds
from skynet_llm.signal.domain import (
    AnalysisFindingRecord,
    DialogueAnalysisRecord,
    DialogueRecord,
    GuidelineSnapshot,
    LocationRecord,
    ManagerRecord,
    SummaryRecord,
    WorkSessionRecord,
)
from skynet_llm.signal.errors import AppError
from skynet_llm.signal.fixtures import create_demo_repository
from skynet_llm.signal.ports import Repository
from skynet_llm.viewer import load_examples


def analysis_record(
    dialogue_id: str = "4",
    analysis_id: str = "1",
    *,
    review: bool = False,
    coverage: str = "complete",
) -> DialogueAnalysisRecord:
    payload = deepcopy(load_examples()[0]["payload"])
    payload["source_coverage"] = coverage
    report = TxtAnalysis.from_payload(payload)
    return DialogueAnalysisRecord(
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


def finding_record(
    analysis: DialogueAnalysisRecord, finding_id: str = "1"
) -> AnalysisFindingRecord:
    item = next(
        i for i in analysis.report.checklist_for_display if i.status == "partial"
    )
    replies = {r.id: r for r in analysis.report.result.transcript.replies}
    return AnalysisFindingRecord(
        id=finding_id,
        analysis_id=analysis.id,
        kind=dto.FindingKind.MANAGER_ERROR,
        title="Уточнение адреса",
        description=item.finding,
        guideline_item=item.id,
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


def summary_record(
    summary_id: str = "1",
    value: date = date(2026, 11, 29),
    manager_id: str = "2",
) -> SummaryRecord:
    start, end = day_bounds(value)
    return SummaryRecord(
        id=summary_id,
        type=dto.SummaryType.MANAGER_DAILY,
        manager_id=manager_id,
        period_start=start,
        period_end=end,
        model_name="deterministic-demo",
        prompt_version="summary-demo-1",
        created_at=DEMO_NOW,
    )


def daily_content(record: SummaryRecord) -> dto.DailySummary:
    assert record.manager_id is not None
    return dto.DailySummary(
        id=record.id,
        manager_id=record.manager_id,
        work_date=record.period_start.astimezone(MOSCOW).date(),
        period_start=record.period_start,
        period_end=record.period_end,
        completed_at=DEMO_NOW,
        coverage=dto.Coverage.PARTIAL,
        reviewed_dialogs=1,
        unreviewed_dialogs=1,
        dialogues_with_findings=1,
        missed_criteria=[],
    )


class StorageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repository = create_demo_repository()

    def test_repository_protocol_assignment(self) -> None:
        repository: Repository = self.repository
        self.assertIn("1", repository.snapshot().locations)

    def test_strict_signed_bigint_ids(self) -> None:
        for value in (1, True, "01", "0", "-1", str(2**63)):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                LocationRecord(id=value, settlement="Учебная точка")  # type: ignore[arg-type]
        self.assertEqual(
            LocationRecord(id=str(2**63 - 1), settlement="X").id, str(2**63 - 1)
        )
        self.assertNotIn(1, self.repository.snapshot().locations)

    def test_domain_constraints(self) -> None:
        for model, payload in (
            (LocationRecord, {"id": "9", "settlement": " "}),
            (ManagerRecord, {"id": "9", "name": ""}),
            (
                WorkSessionRecord,
                dict(
                    id="9",
                    manager_id="1",
                    location_id="1",
                    mobile_office_id=" ",
                    started_at=DEMO_NOW,
                ),
            ),
            (
                WorkSessionRecord,
                dict(
                    id="9",
                    manager_id="1",
                    location_id="1",
                    mobile_office_id="o",
                    started_at=DEMO_NOW,
                    ended_at=DEMO_NOW - timedelta(seconds=1),
                ),
            ),
        ):
            with self.subTest(model=model), self.assertRaises(ValidationError):
                model(**payload)
        old = self.repository.snapshot().dialogues["4"]
        for changes in (
            {"category": None},
            {"outcome": "thinking"},
            {"transcript": " "},
            {"replies": (old.replies[0], old.replies[0])},
            {"occurred_at": DEMO_NOW.replace(tzinfo=None)},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                DialogueRecord(**{**old.__dict__, **changes})
        self.assertEqual(
            DialogueRecord(
                **{**old.__dict__, "category": None, "outcome": "undetermined"}
            ).outcome,
            dto.Outcome.UNDETERMINED,
        )

    def test_foreign_keys_and_no_action(self) -> None:
        repository = self.repository
        for table, record_id in (
            ("locations", "1"),
            ("managers", "1"),
            ("work_sessions", "101"),
        ):
            with self.subTest(table=table), self.assertRaises(AppError):
                repository.delete(table, record_id)  # type: ignore[arg-type]
        self.assertIn("101", repository.snapshot().work_sessions)
        bad = WorkSessionRecord(
            id="999",
            manager_id="999",
            location_id="1",
            mobile_office_id="office-1",
            started_at=DEMO_NOW,
        )
        with self.assertRaises(AppError):
            repository.insert(bad)
        self.assertNotIn("999", repository.snapshot().work_sessions)
        repository.insert(LocationRecord(id="999", settlement="Пустая точка"))
        repository.delete("locations", "999")
        self.assertNotIn("999", repository.snapshot().locations)

    def test_unique_external_manager_and_source(self) -> None:
        with self.assertRaises(AppError):
            self.repository.insert(
                ManagerRecord(id="999", name="X", external_id="demo-manager-1")
            )
        old = self.repository.snapshot().dialogues["4"]
        with self.assertRaises(AppError):
            self.repository.insert(DialogueRecord(**{**old.__dict__, "id": "999"}))
        found = self.repository.find_dialogue_by_source(old.source_message_id)
        self.assertEqual(found, old)
        self.assertIsNone(self.repository.find_dialogue_by_source("missing"))

    def test_input_and_snapshot_deep_copy(self) -> None:
        record = analysis_record()
        finding = finding_record(record)
        saved = self.repository.save_analysis(record, [finding])
        record.report.audit["injected"] = True
        finding.evidence_quotes[0].text = "changed outside repository"
        saved.report.audit["also_injected"] = True
        snapshot = self.repository.snapshot()
        self.assertNotIn("injected", snapshot.dialogue_analyses["1"].report.audit)
        self.assertNotIn("also_injected", snapshot.dialogue_analyses["1"].report.audit)
        snapshot.dialogues["4"].replies[0].text = "changed snapshot"
        self.assertNotEqual(
            self.repository.snapshot().dialogues["4"].replies[0].text,
            "changed snapshot",
        )
        with self.assertRaises(TypeError):
            snapshot.dialogues["999"] = snapshot.dialogues["4"]  # type: ignore[index]

    def test_atomic_rollback_nested_and_next_ids(self) -> None:
        first_id = self.repository.next_id("locations")
        with self.assertRaises(RuntimeError):
            with self.repository.atomic():
                self.repository.insert(
                    LocationRecord(id=first_id, settlement="Rollback")
                )
                self.repository.next_id("locations")
                raise RuntimeError("test")
        self.assertNotIn(first_id, self.repository.snapshot().locations)
        self.assertEqual(self.repository.next_id("locations"), str(int(first_id) + 1))
        with ThreadPoolExecutor(max_workers=8) as pool:
            ids = list(
                pool.map(lambda _: self.repository.next_id("locations"), range(40))
            )
        self.assertEqual(len(set(ids)), 40)

    def test_one_analysis_and_concurrent_acceptance(self) -> None:
        def save(index: int) -> DialogueAnalysisRecord:
            record = analysis_record(analysis_id=str(index + 1))
            return self.repository.save_analysis(record, [])

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(save, range(8)))
        self.assertEqual(len({r.id for r in results}), 1)
        self.assertEqual(len(self.repository.snapshot().dialogue_analyses), 1)

    def test_review_replacement_atomic_with_findings(self) -> None:
        review = analysis_record(review=True)
        self.repository.save_analysis(review, [finding_record(review)])
        completed = analysis_record()
        invalid = finding_record(completed, "2").model_copy(
            update={"guideline_item": "missing"}
        )
        with self.assertRaises(AppError):
            self.repository.save_analysis(completed, [invalid])
        snap = self.repository.snapshot()
        self.assertEqual(
            snap.dialogue_analyses["1"].status, dto.StoredAnalysisStatus.NEEDS_REVIEW
        )
        self.assertEqual(set(snap.analysis_findings), {"1"})
        self.repository.save_analysis(completed, [finding_record(completed, "2")])
        snap = self.repository.snapshot()
        self.assertEqual(
            snap.dialogue_analyses["1"].status, dto.StoredAnalysisStatus.COMPLETED
        )
        self.assertEqual(set(snap.analysis_findings), {"2"})

    def test_invalid_quote_and_analysis_do_not_write(self) -> None:
        analysis = analysis_record()
        finding = finding_record(analysis)
        finding.evidence_quotes[0].text = "invented quote"
        with self.assertRaises(AppError):
            self.repository.save_analysis(analysis, [finding])
        self.assertFalse(self.repository.snapshot().dialogue_analyses)
        for changes in (
            {"checklist_completed_count": None},
            {"checklist_completed_count": 99},
            {"model_name": "invented-model"},
            {"prompt_version": "invented-version"},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                self.repository.save_analysis(analysis.model_copy(update=changes), [])

    def test_report_transcript_and_snapshot_must_match(self) -> None:
        analysis = analysis_record(dialogue_id="1")
        with self.assertRaises(AppError):
            self.repository.save_analysis(analysis, [])
        valid = analysis_record()
        snapshot = valid.guideline_snapshot.model_copy(update={"version": "invented"})
        with self.assertRaises(ValidationError):
            self.repository.save_analysis(
                valid.model_copy(update={"guideline_snapshot": snapshot}), []
            )
        report = deepcopy(valid.report)
        report.checklist_for_display[0].status = "partial"
        with self.assertRaises(ValueError):
            self.repository.save_analysis(
                valid.model_copy(update={"report": report}), []
            )

    def test_absence_requires_complete_transcript(self) -> None:
        analysis = analysis_record(coverage="excerpt")
        finding = finding_record(analysis).model_copy(
            update={
                "evidence_ids": (),
                "evidence_quotes": (),
                "evidence_basis": dto.EvidenceBasis.ABSENCE_IN_TRANSCRIPT,
            }
        )
        with self.assertRaises(AppError):
            self.repository.save_analysis(analysis, [finding])
        complete = analysis_record()
        self.repository.save_analysis(complete, [finding])
        self.assertEqual(len(self.repository.snapshot().analysis_findings), 1)

    def test_published_summary_sources_exact_and_frozen(self) -> None:
        review = analysis_record(review=True)
        self.repository.save_analysis(review, [finding_record(review)])
        record = self.repository.reserve_summary(summary_record())
        before = self.repository.snapshot()
        result = self.repository.publish_summary(
            record.id, daily_content(record), ["1"]
        )
        after = self.repository.snapshot()
        self.assertFalse(before.summary_sources)
        self.assertEqual(set(after.summary_sources), {("1", "1")})
        self.assertEqual(result.status, dto.SummaryStatus.COMPLETED)
        self.assertEqual(
            self.repository.publish_summary(record.id, daily_content(record), []),
            result,
        )
        with self.assertRaises(AppError):
            self.repository.save_analysis(analysis_record(), [])
        for table, key in (
            ("dialogue_analyses", "1"),
            ("analysis_findings", "1"),
            ("dialogues", "4"),
            ("summaries", "1"),
        ):
            with self.subTest(table=table), self.assertRaises(AppError):
                self.repository.delete(table, key)  # type: ignore[arg-type]
        assert isinstance(result.content, dto.DailySummary)
        result.content.missed_criteria.append(
            dto.MissedCriterion(
                id="test",
                rubric_version="test",
                label="test",
                count=0,
                dialogue_ids=[],
            )
        )
        saved_content = self.repository.snapshot().summaries["1"].content
        assert isinstance(saved_content, dto.DailySummary)
        self.assertEqual(saved_content.missed_criteria, [])

    def test_publish_failure_rolls_back_content_and_sources(self) -> None:
        record = self.repository.reserve_summary(summary_record())
        with self.assertRaises(AppError):
            self.repository.publish_summary(record.id, daily_content(record), ["999"])
        snap = self.repository.snapshot()
        self.assertEqual(snap.summaries["1"].status, dto.SummaryStatus.PENDING)
        self.assertIsNone(snap.summaries["1"].content)
        self.assertFalse(snap.summary_sources)

    def test_summary_unique_key_and_state_constraints(self) -> None:
        record = summary_record()
        self.repository.reserve_summary(record)
        other = SummaryRecord(**{**record.__dict__, "id": "2"})
        self.assertEqual(self.repository.reserve_summary(other).id, "1")
        for changes in (
            {"status": "completed"},
            {"status": "failed"},
            {"location_id": "1"},
            {"period_end": record.period_end - timedelta(hours=1)},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                SummaryRecord(**{**record.__dict__, **changes})
        failed = SummaryRecord(
            **{
                **record.__dict__,
                "status": "failed",
                "error_message": "Подготовка недоступна",
            }
        )
        self.repository.update_summary(failed)
        self.repository.update_summary(record)
        self.assertEqual(
            self.repository.snapshot().summaries["1"].status, dto.SummaryStatus.PENDING
        )

    def test_summary_reservation_and_publication_races_keep_one_exact_source_set(
        self,
    ) -> None:
        self.repository.save_analysis(analysis_record("4", "1"), [])
        self.repository.save_analysis(analysis_record("6", "2"), [])
        with ThreadPoolExecutor(max_workers=4) as pool:
            reserved = list(
                pool.map(
                    lambda i: self.repository.reserve_summary(
                        summary_record(str(i + 1))
                    ),
                    range(8),
                )
            )
        self.assertEqual(len({s.id for s in reserved}), 1)
        record = reserved[0]
        with ThreadPoolExecutor(max_workers=4) as pool:
            published = list(
                pool.map(
                    lambda aid: self.repository.publish_summary(
                        record.id, daily_content(record), [aid]
                    ),
                    ("1", "2", "1", "2"),
                )
            )
        self.assertEqual(len(self.repository.snapshot().summaries), 1)
        sources = self.repository.snapshot().summary_sources
        self.assertEqual(len(sources), 1)
        self.assertEqual(len({s.completed_at for s in published}), 1)

    def test_summary_source_cannot_cross_owner_or_period(self) -> None:
        self.repository.save_analysis(analysis_record("5", "1"), [])
        record = self.repository.reserve_summary(summary_record())
        with self.assertRaises(AppError):
            self.repository.publish_summary(record.id, daily_content(record), ["1"])
        self.assertFalse(self.repository.snapshot().summary_sources)
        self.assertEqual(
            self.repository.snapshot().summaries[record.id].status,
            dto.SummaryStatus.PENDING,
        )

    def test_findings_kind_and_evidence_constraints(self) -> None:
        finding = finding_record(analysis_record())
        for changes in (
            {"kind": "client_problem"},
            {"guideline_item": None},
            {"evidence_quotes": ()},
            {"title": " "},
            {"verification_state": "confirmed"},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                AnalysisFindingRecord(**{**finding.__dict__, **changes})
        problem = AnalysisFindingRecord(
            **{
                **finding.__dict__,
                "kind": dto.FindingKind.CLIENT_PROBLEM,
                "guideline_item": None,
                "verification_state": dto.VerificationState.REPORTED,
            }
        )
        self.repository.save_analysis(analysis_record(), [problem])
        self.assertIsNone(
            self.repository.snapshot().analysis_findings["1"].guideline_item
        )


if __name__ == "__main__":
    unittest.main()
