"""Import acceptance, persistence, cutoff and concurrency tests, entirely offline."""

from __future__ import annotations

import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import date, timedelta
from threading import Barrier, Event, Lock
from time import monotonic
from typing import Any, cast
from unittest.mock import patch

from signal_test_data import create_access_test_data

from skynet_llm.contracts import Transcript
from skynet_llm.signal import dto
from skynet_llm.signal.analysis import (
    AnalysisAdapter,
    LocalAnalysisAdapter,
    TeachingAnalysisAdapter,
    ValidatedAnalysisProjection,
)
from skynet_llm.signal.catalog import AccessPolicy
from skynet_llm.signal.clock import DEMO_NOW, FrozenClock, day_bounds
from skynet_llm.signal.demo_audio import make_demo_wav
from skynet_llm.signal.domain import SummaryRecord
from skynet_llm.signal.errors import AppError
from skynet_llm.signal.import_sources import ParsedSegment, TranscriptionResult
from skynet_llm.signal.imports import ImportJobStore, ImportService
from skynet_llm.signal.work import WorkSessionService
from skynet_llm.transport import Completion
from skynet_llm.viewer import load_examples

DAY = date(2026, 11, 29)
UNKNOWN = (
    "R001 | ПОСЕТИТЕЛЬ | Хочу новый учебный тариф.\n"
    "R002 | МЕНЕДЖЕР | Учебная заявка зарегистрирована.\n"
)


def example(key: str = "long_dialog_100") -> dict[str, Any]:
    return deepcopy(next(x["payload"] for x in load_examples() if x["id"] == key))


def visit(key: str = "first", **changes: Any) -> dict[str, Any]:
    return {
        "segmentKey": key,
        "occurredAt": "2026-11-29T09:30:00Z",
        "replies": example()["result"]["transcript"]["replies"],
        "clientType": "new",
        **changes,
    }


def upload(
    source: str = "two-visits", visits: list[dict[str, Any]] | None = None
) -> bytes:
    return json.dumps(
        {
            "sourceId": source,
            "visits": visits
            if visits is not None
            else [
                visit(),
                visit(
                    "second",
                    occurredAt="2026-11-29T12:40:00+03:00",
                    replies=example("confirmed")["result"]["transcript"]["replies"],
                ),
            ],
        },
        ensure_ascii=True,
    ).encode()


class CountingAdapter:
    def __init__(self) -> None:
        self.lock = Lock()
        self.calls: dict[str, int] = {}
        self.fail_once: set[str] = set()
        self.entered = Event()
        self.release = Event()
        self.finished = Event()
        self.block = False
        self.delegate: AnalysisAdapter = TeachingAnalysisAdapter()

    def analyze(
        self,
        segment: ParsedSegment,
        *,
        visit_id: str,
        shift_id: str,
        checklist_version: str | None = None,
    ) -> ValidatedAnalysisProjection:
        with self.lock:
            count = self.calls.get(segment.segment_key, 0) + 1
            self.calls[segment.segment_key] = count
        if self.block:
            self.entered.set()
            if not self.release.wait(3):
                raise RuntimeError("teaching test gate not released")
        try:
            if segment.segment_key in self.fail_once and count == 1:
                raise RuntimeError("secret token and source speech must not escape")
            return self.delegate.analyze(
                segment,
                visit_id=visit_id,
                shift_id=shift_id,
                checklist_version=checklist_version,
            )
        finally:
            self.finished.set()


class SubmittedTransport:
    model_id = "test-submitted"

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
                    {"checklist": items, "checklist_completed_count": len(items)}
                ),
                {},
            )
        return Completion(
            json.dumps(
                {
                    "off_topic_segments": [],
                    "decision": {
                        "status": "submitted",
                        "evidence_ids": ["R002"],
                        "application_reference": None,
                    },
                }
            ),
            {},
        )


class SignalImportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = create_access_test_data()
        self.repo = self.data.repository
        self.policy = AccessPolicy(self.repo, self.data.catalog)
        self.accounts = {a.id: a for a in self.data.accounts}
        self.account = self.accounts["supervisor"]
        self.clock = FrozenClock()
        self.adapter = CountingAdapter()
        self.work = WorkSessionService(
            self.repo, self.data.catalog, self.policy, self.clock
        )

    def service(self, **kwargs: Any) -> ImportService:
        service = ImportService(
            self.repo,
            self.policy,
            self.clock,
            kwargs.pop("analysis_adapter", self.adapter),
            **kwargs,
        )
        self.addCleanup(service.close, wait=True)
        return service

    def create(
        self,
        service: ImportService,
        key: str = "key",
        data: bytes | None = None,
        session: str = "101",
        **kwargs: Any,
    ) -> dto.ImportJob:
        return service.create(
            self.account,
            session,
            "two.json",
            upload() if data is None else data,
            key,
            **kwargs,
        )

    def assert_error(self, status: int, call, *args: Any, **kwargs: Any) -> None:
        with self.assertRaises(AppError) as caught:
            call(*args, **kwargs)
        self.assertEqual(caught.exception.status, status)
        self.assertNotIn("secret", str(caught.exception))

    def test_two_visits_repeat_and_concurrent_acceptance_reserve_one_job(self) -> None:
        service = self.service()
        baseline = len(self.repo.snapshot().dialogues)
        with ThreadPoolExecutor(max_workers=6) as pool:
            jobs = list(pool.map(lambda _: self.create(service), range(10)))
        self.assertEqual({j.id for j in jobs}, {"import-1"})
        self.assertTrue(all(j.status == dto.ImportStatus.QUEUED for j in jobs))
        # Admission persists the latest real source as a close-boundary witness.
        self.assertEqual(len(self.repo.snapshot().dialogues), baseline + 1)
        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(service.process, [jobs[0].id] * 3))
        result = service.get(self.account, jobs[0].id)
        self.assertEqual(result.status, dto.ImportStatus.COMPLETED)
        self.assertEqual(
            (
                result.detected_segments,
                result.completed_segments,
                result.failed_segments,
            ),
            (2, 2, 0),
        )
        self.assertEqual(len(self.repo.snapshot().dialogues), baseline + 2)
        self.assertEqual(self.adapter.calls, {"first": 1, "second": 1})
        self.assertEqual(self.create(service).id, result.id)

    def test_different_keys_same_source_reuse_dialogues_and_analysis(self) -> None:
        service = self.service()
        first = self.create(service)
        second = self.create(service, "another-key")
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(service.process, [first.id, second.id]))
        left = service.get(self.account, first.id)
        right = service.get(self.account, second.id)
        self.assertEqual(left.dialogues, right.dialogues)
        self.assertEqual(len(self.repo.snapshot().dialogue_analyses), 2)
        self.assertEqual(self.adapter.calls, {"first": 1, "second": 1})

    def test_key_context_changes_and_source_reassignment_are_409(self) -> None:
        service = self.service()
        self.create(service)
        for kwargs in (
            {"data": upload() + b" "},
            {"session": "102"},
            {"source_occurred_at": "2026-11-29T10:00:00Z"},
        ):
            self.assert_error(409, self.create, service, **kwargs)
        self.assert_error(
            409, service.create, self.account, "101", "renamed.json", upload(), "key"
        )
        self.assert_error(409, self.create, service, "different-key", session="102")
        changed = upload(visits=[visit(clientType="existing"), visit("second")])
        self.assert_error(409, self.create, service, "changed", changed)
        self.assertEqual(len(service.store.snapshot()), 1)

    def test_authorization_before_format_key_lookup_and_foreign_job_lookup(
        self,
    ) -> None:
        service = self.service()
        self.assert_error(
            403,
            service.create,
            self.accounts["manager-1"],
            "101",
            "bad.exe",
            b"\0",
            "key",
        )
        limited = self.accounts["supervisor-limited"]
        self.assert_error(404, service.create, limited, "103", "bad", b"\0", "key")
        self.assert_error(403, service.create, self.account, "124", "bad", b"\0", "key")
        foreign = self.create(service, data=upload("foreign"), session="103")
        self.assert_error(404, service.get, limited, foreign.id)
        self.assert_error(404, service.retry, limited, foreign.id)
        self.assert_error(403, service.get, self.accounts["manager-1"], foreign.id)
        # Requested session is visible, but the globally colliding key is not.
        self.assert_error(
            404, service.create, limited, "101", "two.json", upload(), "key"
        )
        self.assert_error(404, service.get, limited, "missing-job")

    def test_replay_accepted_after_close_and_finalisation_but_new_import_denied(
        self,
    ) -> None:
        service = self.service()
        job = self.create(service)
        self.work.close(self.account, "101")
        with self.repo.atomic():
            self.repo.finalise_day("1", DAY)
            pending = service.pending_for_day("1", DAY, self.clock.now())
        self.assertEqual(pending, (job.id,))
        self.assertEqual(self.create(service).id, job.id)
        self.assert_error(409, self.create, service, "new-key", upload("new-source"))
        service.process(job.id)
        self.assertEqual(
            service.get(self.account, job.id).status, dto.ImportStatus.COMPLETED
        )

    def test_same_instant_accepted_source_has_valid_close_boundary_and_stays_readable(
        self,
    ) -> None:
        service = self.service()
        job = service.create(
            self.account, "101", "now.txt", UNKNOWN.encode(), "now", DEMO_NOW
        )
        self.assertEqual(job.status, dto.ImportStatus.QUEUED)
        self.assertEqual(len(job.dialogues), 1)
        dialogue_id = job.dialogues[0].dialogue_id
        self.assertEqual(job.dialogues[0].analysis_status, dto.AnalysisStatus.QUEUED)
        before = self.repo.snapshot().dialogues[dialogue_id]
        self.assertEqual(before.occurred_at, DEMO_NOW)
        self.assertEqual(before.received_at, DEMO_NOW)
        self.assertEqual(before.transcript, UNKNOWN)
        self.assertFalse(self.repo.snapshot().dialogue_analyses)
        self.assertIn(dialogue_id, service.attributes())
        self.assert_error(409, self.work.close, self.account, "101")
        self.assertIsNone(self.repo.snapshot().work_sessions["101"].ended_at)
        service.process(job.id)
        result = service.get(self.account, job.id)
        self.assertEqual(result.status, dto.ImportStatus.COMPLETED)
        self.assertEqual((result.completed_segments, result.failed_segments), (1, 0))
        self.assertEqual(service.retry(self.account, job.id), result)
        # The source instant is not shifted: only an actual later close is valid.
        self.clock.advance(timedelta(microseconds=1))
        closed = self.work.close(self.account, "101")
        self.assertGreater(closed.ended_at, before.occurred_at)
        self.repo.finalise_day("1", DAY)
        replay = service.create(
            self.account, "101", "now.txt", UNKNOWN.encode(), "now", DEMO_NOW
        )
        self.assertEqual(replay, result)
        self.assertEqual(self.repo.snapshot().dialogues[dialogue_id], before)
        self.assert_error(
            409,
            service.create,
            self.account,
            "101",
            "later.txt",
            UNKNOWN.encode(),
            "new-key",
            DEMO_NOW,
        )

    def test_same_instant_running_analysis_after_close_can_fail_and_retry_safely(
        self,
    ) -> None:
        self.adapter.block = True
        self.adapter.fail_once.add("single")
        service = self.service()
        job = service.create(
            self.account, "101", "now.txt", UNKNOWN.encode(), "running", DEMO_NOW
        )
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(service.process, job.id)
            try:
                self.assertTrue(self.adapter.entered.wait(2))
                self.assert_error(409, self.work.close, self.account, "101")
                self.clock.advance(timedelta(microseconds=1))
                self.work.close(self.account, "101")
            finally:
                self.adapter.release.set()
            future.result(timeout=3)
        result = service.get(self.account, job.id)
        self.assertEqual(result.status, dto.ImportStatus.FAILED)
        self.assertTrue(result.errors[0].retryable)
        self.assertEqual(len(result.dialogues), 1)
        dialogue_id = result.dialogues[0].dialogue_id
        self.assertEqual(
            self.repo.snapshot().dialogues[dialogue_id].occurred_at, DEMO_NOW
        )
        self.assertIn(dialogue_id, service.attributes())
        queued = service.retry(self.account, job.id)
        self.assertEqual(queued.id, job.id)
        service.process(job.id)
        final = service.get(self.account, job.id)
        self.assertEqual(final.status, dto.ImportStatus.COMPLETED)
        self.assertEqual(final.dialogues[0].dialogue_id, dialogue_id)
        self.assertEqual(self.adapter.calls, {"single": 2})

    def test_concurrent_same_instant_accept_close_never_loses_accepted_source(
        self,
    ) -> None:
        service = self.service()
        gate = Barrier(2)

        def accept() -> dto.ImportJob:
            gate.wait(timeout=2)
            return service.create(
                self.account, "101", "now.txt", UNKNOWN.encode(), "race", DEMO_NOW
            )

        def close() -> dto.WorkSession:
            gate.wait(timeout=2)
            return self.work.close(self.account, "101")

        with ThreadPoolExecutor(max_workers=2) as executor:
            accepted = executor.submit(accept)
            closed = executor.submit(close)
            outcomes: list[object] = []
            for future in (accepted, closed):
                try:
                    outcomes.append(future.result(timeout=3))
                except AppError as error:
                    self.assertEqual(error.status, 409)
                    outcomes.append(error)
        self.assertEqual(sum(isinstance(value, AppError) for value in outcomes), 1)
        if isinstance(outcomes[0], dto.ImportJob):
            job = outcomes[0]
            self.assertEqual(len(job.dialogues), 1)
            self.clock.advance(timedelta(microseconds=1))
            self.work.close(self.account, "101")
            service.process(job.id)
            result = service.get(self.account, job.id)
            self.assertEqual(result.status, dto.ImportStatus.COMPLETED)
            self.assertEqual(len(result.dialogues), 1)
        else:
            self.assertFalse(service.store.snapshot())
            self.assertFalse(service.attributes())
            self.assertIsNotNone(self.repo.snapshot().work_sessions["101"].ended_at)

    def test_latest_accepted_visit_witness_protects_all_pending_times_on_clock_rewind(
        self,
    ) -> None:
        service = self.service()
        job = self.create(service)
        self.assertEqual([d.segment_key for d in job.dialogues], ["second"])
        witness_id = job.dialogues[0].dialogue_id
        witness = self.repo.snapshot().dialogues[witness_id]
        self.clock.set(witness.occurred_at)
        self.assert_error(409, self.work.close, self.account, "101")
        self.clock.advance(timedelta(microseconds=1))
        self.work.close(self.account, "101")
        service.process(job.id)
        result = service.get(self.account, job.id)
        self.assertEqual(result.status, dto.ImportStatus.COMPLETED)
        self.assertEqual((result.completed_segments, result.failed_segments), (2, 0))
        self.assertEqual(self.repo.snapshot().dialogues[witness_id], witness)

    def test_close_boundary_does_not_admit_future_or_true_outside_session_times(
        self,
    ) -> None:
        service = self.service()
        body = upload(
            visits=[
                visit("now", occurredAt=DEMO_NOW.isoformat()),
                visit(
                    "future",
                    occurredAt=(DEMO_NOW + timedelta(microseconds=1)).isoformat(),
                ),
                visit("before", occurredAt="2026-11-29T06:59:59.999999Z"),
                visit("midnight", occurredAt="2026-11-29T21:00:00Z"),
            ]
        )
        job = self.create(service, data=body)
        self.assertEqual([d.segment_key for d in job.dialogues], ["now"])
        self.assertEqual(job.failed_segments, 3)
        self.assert_error(409, self.work.close, self.account, "101")
        self.clock.advance(timedelta(microseconds=1))
        self.work.close(self.account, "101")
        service.process(job.id)
        result = service.get(self.account, job.id)
        self.assertEqual(result.status, dto.ImportStatus.PARTIAL)
        self.assertEqual((result.completed_segments, result.failed_segments), (1, 3))
        self.assertEqual(self.adapter.calls, {"now": 1})
        self.assertEqual(service.retry(self.account, job.id), result)

    def test_parse_and_interval_errors_preserve_good_segments(self) -> None:
        service = self.service()
        body = upload(
            visits=[
                visit("good", occurredAt="2026-11-29T10:00:00+03:00"),
                visit("before", occurredAt="2026-11-29T06:59:59Z"),
                visit("end", occurredAt="2026-11-29T21:00:00Z"),
                visit("naive", occurredAt="2026-11-29T09:00:00"),
                visit("missing", occurredAt=None),
                visit("bad-type", category=1),
            ]
        )
        job = self.create(service, data=body)
        service.process(job.id)
        result = service.get(self.account, job.id)
        self.assertEqual(result.status, dto.ImportStatus.PARTIAL)
        self.assertEqual(
            (
                result.detected_segments,
                result.completed_segments,
                result.failed_segments,
            ),
            (6, 1, 5),
        )
        self.assertEqual(result.dialogues[0].segment_key, "good")
        self.assertEqual(self.adapter.calls, {"good": 1})
        self.assertEqual(service.retry(self.account, job.id), result)
        service.process(job.id)
        self.assertEqual(self.adapter.calls, {"good": 1})

    def test_upload_size_actual_format_and_source_errors_have_safe_status(self) -> None:
        service = self.service(max_upload_bytes=100)
        for filename, data, status in (
            ("large.json", b"x" * 101, 413),
            ("binary.txt", b"\0binary", 415),
            ("invalid.json", b"{", 422),
            ("invalid.txt", b"\xff", 422),
            ("fake.wav", b"not audio", 415),
        ):
            self.assert_error(
                status, service.create, self.account, "101", filename, data, filename
            )
        self.assertFalse(service.store.snapshot())

    def test_parse_only_failures_create_failed_job_without_dialogue_or_analysis(
        self,
    ) -> None:
        service = self.service()
        before = len(self.repo.snapshot().dialogues)
        job = self.create(service, data=upload(visits=[visit(occurredAt=None)]))
        service.process(job.id)
        result = service.get(self.account, job.id)
        self.assertEqual(result.status, dto.ImportStatus.FAILED)
        self.assertEqual((result.completed_segments, result.failed_segments), (0, 1))
        self.assertFalse(result.dialogues)
        self.assertEqual(len(self.repo.snapshot().dialogues), before)
        self.assertFalse(self.repo.snapshot().dialogue_analyses)
        self.assertFalse(self.adapter.calls)
        self.assertEqual(service.retry(self.account, job.id), result)

    def test_future_visit_not_accepted_into_open_session(self) -> None:
        service = self.service()
        job = self.create(
            service, data=upload(visits=[visit(occurredAt="2026-11-29T12:01:00Z")])
        )
        service.process(job.id)
        result = service.get(self.account, job.id)
        self.assertEqual(result.status, dto.ImportStatus.FAILED)
        self.assertEqual(result.errors[0].code, "outside_session")
        self.assertFalse(result.dialogues)

    def test_demo_audio_import_and_arbitrary_audio_without_provider(self) -> None:
        service = self.service()
        data = make_demo_wav()
        job = service.create(
            self.account,
            "101",
            "teaching.wav",
            data,
            "wav",
            "2026-11-29T09:30:00Z",
        )
        service.process(job.id)
        result = service.get(self.account, job.id)
        self.assertEqual(result.status, dto.ImportStatus.COMPLETED)
        stored = self.repo.snapshot().dialogues[result.dialogues[0].dialogue_id]
        self.assertEqual(len(stored.replies), 100)
        changed = bytearray(data)
        changed[-1] ^= 1
        self.assert_error(
            422,
            service.create,
            self.account,
            "101",
            "real.wav",
            bytes(changed),
            "unconfigured",
            "2026-11-29T09:30:00Z",
        )

    def test_atomic_analysis_write_failure_retains_source_and_safe_retry(self) -> None:
        service = self.service()
        job = self.create(service, data=upload(visits=[visit()]))
        with patch.object(self.repo, "save_analysis", side_effect=OSError("secret")):
            service.process(job.id)
        failed = service.get(self.account, job.id)
        self.assertEqual(failed.status, dto.ImportStatus.FAILED)
        self.assertTrue(failed.errors[0].retryable)
        self.assertFalse(self.repo.snapshot().dialogue_analyses)
        self.assertFalse(self.repo.snapshot().analysis_findings)
        self.assertEqual(len(service.attributes()), 1)
        dialogue_id = failed.dialogues[0].dialogue_id
        service.retry(self.account, job.id)
        service.process(job.id)
        result = service.get(self.account, job.id)
        self.assertEqual(result.status, dto.ImportStatus.COMPLETED)
        self.assertEqual(result.dialogues[0].dialogue_id, dialogue_id)

    def test_failed_analysis_keeps_transcript_attributes_and_only_failed_retry(
        self,
    ) -> None:
        self.adapter.fail_once.add("second")
        service = self.service()
        job = self.create(service)
        service.process(job.id)
        failed = service.get(self.account, job.id)
        self.assertEqual(failed.status, dto.ImportStatus.PARTIAL)
        self.assertEqual((failed.completed_segments, failed.failed_segments), (1, 1))
        self.assertTrue(failed.errors[0].retryable)
        self.assertNotIn("secret", failed.model_dump_json())
        self.assertEqual(len(service.attributes()), 2)
        failed_id = next(
            d.dialogue_id
            for d in failed.dialogues
            if d.analysis_status == dto.AnalysisStatus.FAILED
        )
        self.assertEqual(
            service.status_for_dialogue(failed_id), dto.AnalysisStatus.FAILED
        )
        self.assertTrue(self.repo.snapshot().dialogues[failed_id].transcript)
        queued = service.retry(self.account, job.id)
        self.assertEqual(queued.id, job.id)
        self.assertEqual(queued.status, dto.ImportStatus.QUEUED)
        service.process(job.id)
        self.assertEqual(
            service.get(self.account, job.id).status, dto.ImportStatus.COMPLETED
        )
        self.assertEqual(self.adapter.calls, {"first": 1, "second": 2})

    def test_malformed_adapter_report_creates_no_analysis_and_is_not_retryable(
        self,
    ) -> None:
        class Invalid:
            def analyze(self, *args: Any, **kwargs: Any) -> ValidatedAnalysisProjection:
                return cast(ValidatedAnalysisProjection, {"result": None})

        service = self.service(analysis_adapter=Invalid())
        job = self.create(service, data=upload(visits=[visit()]))
        service.process(job.id)
        result = service.get(self.account, job.id)
        self.assertEqual(result.status, dto.ImportStatus.FAILED)
        self.assertFalse(result.errors[0].retryable)
        self.assertEqual(result.errors[0].code, "invalid_analysis")
        self.assertFalse(self.repo.snapshot().dialogue_analyses)
        self.assertEqual(len(service.attributes()), 1)
        self.assertEqual(service.retry(self.account, job.id), result)

    def test_mutated_projection_is_revalidated_before_aggregate_write(self) -> None:
        class Invalid:
            def analyze(
                self, segment: ParsedSegment, **kwargs: Any
            ) -> ValidatedAnalysisProjection:
                result = TeachingAnalysisAdapter().analyze(segment, **kwargs)
                result.full_report.result.transcript.replies[
                    0
                ].text += " Foreign visit."
                return result

        service = self.service(analysis_adapter=Invalid())
        job = self.create(service, data=upload(visits=[visit()]))
        service.process(job.id)
        result = service.get(self.account, job.id)
        self.assertEqual(result.status, dto.ImportStatus.FAILED)
        self.assertFalse(self.repo.snapshot().dialogue_analyses)

    def test_full_reports_counts_snapshot_quotes_and_no_fabricated_external_ids(
        self,
    ) -> None:
        service = self.service()
        job = self.create(service)
        service.process(job.id)
        snap = self.repo.snapshot()
        self.assertEqual(len(snap.dialogue_analyses), 2)
        self.assertTrue(snap.analysis_findings)
        for analysis in snap.dialogue_analyses.values():
            dialogue = snap.dialogues[analysis.dialogue_id]
            self.assertIsNone(dialogue.external_application_id)
            self.assertIsNone(dialogue.external_client_id)
            self.assertIsNone(analysis.client_feedback)
            self.assertEqual(analysis.report.result.visit_id, dialogue.id)
            self.assertEqual(analysis.report.result.shift_id, dialogue.work_session_id)
            self.assertEqual(
                analysis.checklist_completed_count,
                sum(i.status == "met" for i in analysis.report.checklist_for_display),
            )
            self.assertEqual(
                analysis.guideline_snapshot.model_dump(mode="json"),
                analysis.report.result.checklist_config.model_dump(mode="json"),
            )
        for finding in snap.analysis_findings.values():
            analysis = snap.dialogue_analyses[finding.analysis_id]
            index = {r.id: r for r in snap.dialogues[analysis.dialogue_id].replies}
            for quote in finding.evidence_quotes:
                self.assertEqual(
                    (quote.role, quote.text),
                    (index[quote.reply_id].role, index[quote.reply_id].text),
                )

    def test_unknown_is_completed_transport_needs_review_analysis_and_default_retry_noop(
        self,
    ) -> None:
        service = self.service()
        job = service.create(
            self.account, "101", "new.txt", UNKNOWN.encode(), "unknown", DEMO_NOW
        )
        replay = service.create(
            self.account,
            "101",
            "new.txt",
            UNKNOWN.encode(),
            "unknown",
            "2026-11-29T15:00:00+03:00",
        )
        self.assertEqual(replay.id, job.id)
        service.process(job.id)
        result = service.get(self.account, job.id)
        self.assertEqual(result.status, dto.ImportStatus.COMPLETED)
        self.assertEqual(
            result.dialogues[0].analysis_status, dto.AnalysisStatus.NEEDS_REVIEW
        )
        analysis = next(iter(self.repo.snapshot().dialogue_analyses.values()))
        self.assertIsNone(analysis.report.result.routing)
        self.assertFalse(self.repo.snapshot().analysis_findings)
        self.assertEqual(
            next(iter(service.attributes().values())).client_type,
            dto.ClientType.UNKNOWN,
        )
        self.assertEqual(service.retry(self.account, job.id), result)
        self.assertEqual(self.adapter.calls, {"single": 1})

    def test_explicit_needs_review_refinement_keeps_analysis_id(self) -> None:
        service = self.service()
        job = service.create(
            self.account, "101", "new.txt", UNKNOWN.encode(), "k", DEMO_NOW
        )
        service.process(job.id)
        before = next(iter(self.repo.snapshot().dialogue_analyses.values()))
        self.adapter.delegate = LocalAnalysisAdapter(SubmittedTransport())
        service.retry(self.account, job.id, refine_needs_review=True)
        service.process(job.id)
        after = next(iter(self.repo.snapshot().dialogue_analyses.values()))
        self.assertEqual(before.id, after.id)
        self.assertEqual(after.status, dto.StoredAnalysisStatus.COMPLETED)
        self.assertEqual(service.get(self.account, job.id).completed_segments, 1)
        self.assertEqual(self.adapter.calls, {"single": 2})

    def publish(self, analysis_id: str) -> None:
        start, end = day_bounds(DAY)
        record = self.repo.reserve_summary(
            SummaryRecord(
                id=self.repo.next_id("summaries"),
                type=dto.SummaryType.MANAGER_DAILY,
                manager_id="1",
                period_start=start,
                period_end=end,
                model_name="test",
                prompt_version="test",
                created_at=self.clock.now(),
            )
        )
        self.repo.publish_summary(
            record.id,
            dto.DailySummary(
                id=record.id,
                manager_id="1",
                work_date=DAY,
                period_start=start,
                period_end=end,
                completed_at=self.clock.now(),
                coverage=dto.Coverage.PARTIAL,
                reviewed_dialogs=0,
                unreviewed_dialogs=1,
                dialogues_with_findings=0,
                missed_criteria=[],
            ),
            [analysis_id],
        )

    def test_late_refinement_cannot_mutate_published_report_or_source_links(
        self,
    ) -> None:
        service = self.service()
        job = service.create(
            self.account,
            "101",
            "new.txt",
            UNKNOWN.encode(),
            "published",
            "2026-11-29T11:00:00Z",
        )
        service.process(job.id)
        before = next(iter(self.repo.snapshot().dialogue_analyses.values()))
        self.adapter.delegate = LocalAnalysisAdapter(SubmittedTransport())
        self.adapter.block = True
        service.retry(self.account, job.id, refine_needs_review=True)
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(service.process, job.id)
            try:
                self.assertTrue(self.adapter.entered.wait(2))
                self.publish(before.id)
                links = self.repo.snapshot().summary_sources
            finally:
                self.adapter.release.set()
            future.result(timeout=3)
        snap = self.repo.snapshot()
        self.assertEqual(snap.dialogue_analyses[before.id], before)
        self.assertEqual(snap.summary_sources, links)
        self.assertEqual(
            service.get(self.account, job.id).status, dto.ImportStatus.FAILED
        )
        self.assertEqual(
            service.retry(self.account, job.id, refine_needs_review=True).status,
            dto.ImportStatus.FAILED,
        )

    def test_cutoff_selects_only_accepted_manager_day_and_monotonic_wait(self) -> None:
        service = self.service()
        first = self.create(service)
        cutoff = self.clock.now()
        self.clock.advance(timedelta(seconds=1))
        later = self.create(service, "later", upload("later"))
        self.create(service, "manager2", upload("manager2"), session="102")
        self.assertEqual(service.accepted_jobs("1", DAY, cutoff), (first.id,))
        self.assertEqual(service.pending_for_day("1", DAY, cutoff), (first.id,))
        start = monotonic()
        self.assertFalse(service.wait_for_day("1", DAY, cutoff, 0.01))
        self.assertLess(monotonic() - start, 1)
        service.start_workers()
        future = service.schedule(first.id)
        self.assertTrue(service.wait_for_day("1", DAY, cutoff, 2))
        future.result(timeout=2)
        self.assertEqual(
            service.get(self.account, later.id).status, dto.ImportStatus.QUEUED
        )
        self.assertFalse(service.pending_for_day("1", DAY, cutoff))
        self.assertTrue(service.wait_for_day("1", date(2026, 11, 28), cutoff, 0))

    def test_timeout_late_result_has_no_write_and_explicit_retry_recovers(self) -> None:
        self.adapter.block = True
        service = self.service(analysis_timeout=0.02)
        job = self.create(service, data=upload(visits=[visit()]))
        try:
            service.process(job.id)
            result = service.get(self.account, job.id)
            self.assertEqual(result.status, dto.ImportStatus.FAILED)
            self.assertTrue(result.errors[0].retryable)
            self.assertFalse(self.repo.snapshot().dialogue_analyses)
        finally:
            self.adapter.release.set()
        self.assertTrue(self.adapter.finished.wait(2))
        self.assertFalse(self.repo.snapshot().dialogue_analyses)
        service.retry(self.account, job.id)
        service.process(job.id)
        self.assertEqual(
            service.get(self.account, job.id).status, dto.ImportStatus.COMPLETED
        )

    def test_configured_bounded_automatic_attempts(self) -> None:
        self.adapter.fail_once.add("first")
        service = self.service(max_attempts=2)
        job = self.create(service, data=upload(visits=[visit()]))
        service.process(job.id)
        self.assertEqual(self.adapter.calls, {"first": 2})
        self.assertEqual(
            service.get(self.account, job.id).status, dto.ImportStatus.COMPLETED
        )

    def test_dto_store_and_attribute_snapshots_are_detached(self) -> None:
        store = ImportJobStore(self.repo)
        service = self.service(store=store)
        self.assertIs(store.lock, self.repo.lock)
        job = self.create(service)
        copy = store.snapshot()[job.id]
        copy.segments[0].segment.normalized_transcript.replies[0].text = "Changed"
        copy.parse_errors.clear()
        service.process(job.id)
        result = service.get(self.account, job.id)
        result.dialogues.clear()
        self.assertEqual(len(service.get(self.account, job.id).dialogues), 2)
        attrs = service.attributes()
        first = next(iter(attrs.values()))
        object.__setattr__(first, "client_type", dto.ClientType.EXISTING)
        self.assertEqual(
            service.attributes()[first.dialogue_id].client_type, dto.ClientType.NEW
        )
        with self.assertRaises(TypeError):
            cast(dict, attrs)["unknown"] = first

    def test_executor_injection_does_not_schedule_until_requested_and_stop_is_explicit(
        self,
    ) -> None:
        with ThreadPoolExecutor(max_workers=1) as executor:
            service = self.service(executor=executor)
            job = self.create(service)
            self.assertEqual(
                service.get(self.account, job.id).status, dto.ImportStatus.QUEUED
            )
            service.schedule(job.id).result(timeout=3)
            service.stop(wait=True)
            self.assertEqual(self.create(service).id, job.id)
            self.assert_error(503, self.create, service, "new", upload("new"))
            with self.assertRaises(RuntimeError):
                service.schedule(job.id)
            self.assertEqual(executor.submit(lambda: 42).result(), 42)

    def test_transcription_preflight_is_outside_lock_and_close_rechecked_atomically(
        self,
    ) -> None:
        entered, release = Event(), Event()

        class Transcriber:
            def transcribe(
                self, data: bytes, *, media_format: str
            ) -> TranscriptionResult:
                entered.set()
                if not release.wait(3):
                    raise RuntimeError("test gate")
                return TranscriptionResult(
                    Transcript.model_validate(example()["result"]["transcript"])
                )

        service = self.service(transcriber=Transcriber())
        wav = bytearray(make_demo_wav())
        wav[-1] ^= 1
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(
                service.create,
                self.account,
                "101",
                "other.wav",
                bytes(wav),
                "preflight",
                "2026-11-29T09:30:00Z",
            )
            try:
                self.assertTrue(entered.wait(2))
                self.work.close(self.account, "101")
            finally:
                release.set()
            with self.assertRaises(AppError) as caught:
                future.result(timeout=3)
        self.assertEqual(caught.exception.status, 409)
        self.assertFalse(service.store.snapshot())


if __name__ == "__main__":
    unittest.main()
