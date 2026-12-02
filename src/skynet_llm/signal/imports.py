"""In-memory import orchestration; explicit scheduling, no HTTP or durable queue."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from concurrent.futures import Executor, Future, ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import date, datetime
from hashlib import sha256
from math import isfinite
from threading import BoundedSemaphore, Condition
from time import monotonic
from types import MappingProxyType
from typing import Literal, TypeVar

from ..contracts import ChecklistConfig
from ..presentation import TxtAnalysis
from . import dto
from .analysis import (
    AnalysisAdapter,
    AnalysisMetadata,
    ValidatedAnalysisProjection,
    validate_analysis_projection,
)
from .catalog import AccessPolicy, Account
from .clock import aware_utc, day_bounds, work_date
from .domain import (
    AnalysisFindingRecord,
    ClientFeedback,
    DialogueAnalysisRecord,
    DialogueRecord,
    GuidelineSnapshot,
    WorkSessionRecord,
)
from .errors import AppError, conflict, forbidden, not_found
from .import_sources import (
    DEFAULT_MAX_BYTES,
    ImportSourceError,
    ParsedSegment,
    TranscriptionAdapter,
    TranscriptionResult,
    parse_upload,
)
from .import_sources import aware_utc as source_time
from .ports import Clock, DialogueAttributes, Repository

T = TypeVar("T")
SegmentStatus = Literal["queued", "processing", "completed", "failed"]
TERMINAL = {
    dto.ImportStatus.COMPLETED,
    dto.ImportStatus.PARTIAL,
    dto.ImportStatus.FAILED,
}
RECORDING_KEY_PREFIX = "recording:"


@dataclass
class ImportSegmentState:
    segment: ParsedSegment
    dialogue_id: str
    status: SegmentStatus = "queued"
    error: dto.ImportSegmentError | None = None
    refine: bool = False


@dataclass
class ImportJobState:
    id: str
    idempotency_key: str
    fingerprint: str
    work_session_id: str
    manager_id: str
    work_date: date
    accepted_at: datetime
    detected_segments: int
    segments: list[ImportSegmentState]
    parse_errors: list[dto.ImportSegmentError] = field(default_factory=list)
    status: dto.ImportStatus = dto.ImportStatus.QUEUED
    running: bool = False
    client_recording: bool = False


@dataclass(frozen=True)
class _SourceClaim:
    work_session_id: str
    fingerprint: str
    dialogue_id: str


class ImportJobStore:
    """Trusted internal store; detached snapshots, sharing repository's RLock."""

    def __init__(self, repository: Repository):
        self.repository = repository
        self.lock = repository.lock
        self.condition = Condition(self.lock)
        self._jobs: dict[str, ImportJobState] = {}
        self._keys: dict[str, str] = {}
        self._sources: dict[str, _SourceClaim] = {}
        self._busy_sources: set[str] = set()
        self._attributes: dict[str, DialogueAttributes] = {}
        self._counter = 0

    def snapshot(self) -> Mapping[str, ImportJobState]:
        with self.lock:
            return MappingProxyType(deepcopy(self._jobs))


class _ProviderFailure(RuntimeError):
    pass


class _TimedTranscriber:
    def __init__(self, service: ImportService, provider: TranscriptionAdapter):
        self.service = service
        self.provider = provider

    def transcribe(
        self, data: bytes, *, media_format: Literal["wav", "mp3"]
    ) -> TranscriptionResult:
        return self.service._provider_call(
            lambda: self.provider.transcribe(data, media_format=media_format),
            self.service.transcription_timeout,
        )


class ImportService:
    def __init__(
        self,
        repository: Repository,
        policy: AccessPolicy,
        clock: Clock,
        analysis_adapter: AnalysisAdapter,
        transcriber: TranscriptionAdapter | None = None,
        *,
        store: ImportJobStore | None = None,
        max_upload_bytes: int = DEFAULT_MAX_BYTES,
        max_segments: int = 100,
        checklist_version: str | None = None,
        executor: Executor | None = None,
        analysis_timeout: float = 30.0,
        transcription_timeout: float = 30.0,
        source_wait_timeout: float = 30.0,
        max_attempts: int = 1,
        provider_workers: int = 2,
    ):
        if (
            max_upload_bytes <= 0
            or max_segments <= 0
            or not all(
                isfinite(t)
                for t in (analysis_timeout, transcription_timeout, source_wait_timeout)
            )
            or min(analysis_timeout, transcription_timeout, source_wait_timeout) <= 0
            or not 1 <= max_attempts <= 5
            or provider_workers <= 0
        ):
            raise ValueError("Positive limits and 1..5 provider attempts required")
        self.repository = repository
        self.policy = policy
        self.clock = clock
        self.analysis_adapter = analysis_adapter
        self.store = store if store is not None else ImportJobStore(repository)
        if (
            self.store.repository is not repository
            or self.store.lock is not repository.lock
        ):
            raise ValueError("Import store must share the same repository")
        self.max_upload_bytes = max_upload_bytes
        self.max_segments = max_segments
        self.checklist_version = checklist_version
        self.analysis_timeout = analysis_timeout
        self.transcription_timeout = transcription_timeout
        self.source_wait_timeout = source_wait_timeout
        self.max_attempts = max_attempts
        self._executor = executor
        self._owns_executor = False
        self._providers = ThreadPoolExecutor(
            max_workers=provider_workers, thread_name_prefix="signal-provider"
        )
        self._slots = BoundedSemaphore(provider_workers)
        self._admissions = BoundedSemaphore(1)
        self._admitting: dict[str, str] = {}
        self._transcriber = (
            _TimedTranscriber(self, transcriber) if transcriber is not None else None
        )
        self._attributes = self.store._attributes
        self._closed = False

    def _provider_call(self, call: Callable[[], T], timeout: float) -> T:
        for attempt in range(self.max_attempts):
            if not self._slots.acquire(blocking=False):
                raise _ProviderFailure("provider_busy")
            try:
                future = self._providers.submit(call)
            except RuntimeError:
                self._slots.release()
                raise _ProviderFailure("provider_stopped") from None
            future.add_done_callback(lambda _: self._slots.release())
            try:
                return future.result(timeout=timeout)
            except TimeoutError:
                future.cancel()
            except ValueError:
                raise
            except Exception:
                # This is the external-call boundary, not repository/domain code.
                pass
            if attempt + 1 == self.max_attempts:
                raise _ProviderFailure("provider_failed") from None
        raise _ProviderFailure("provider_failed")

    def _open_session(self, account: Account, session_id: str) -> WorkSessionRecord:
        snap = self.repository.snapshot()
        session = self.policy.session(account, session_id, snap)
        if not snap.managers[session.manager_id].is_active:
            raise forbidden()
        if (
            session.ended_at is not None
            or (session.manager_id, work_date(session.started_at))
            in snap.finalised_days
        ):
            raise conflict()
        return session

    def _existing(
        self, account: Account, key: str, fingerprint: str
    ) -> ImportJobState | None:
        existing_id = self.store._keys.get(key)
        if existing_id is None:
            return None
        entry = self.store._jobs[existing_id]
        self.policy.session(account, entry.work_session_id)
        if entry.fingerprint != fingerprint:
            raise conflict()
        return entry

    @staticmethod
    def _segment_fingerprint(segment: ParsedSegment) -> str:
        value = {
            "source": segment.source_message_id,
            "at": segment.occurred_at.isoformat(),
            "transcript": segment.transcript,
            "replies": segment.normalized_transcript.model_dump(mode="json"),
            "client": segment.client_type,
            "category": segment.category,
            "outcome": segment.outcome,
            "coverage": segment.source_coverage,
        }
        return sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()

    def create(
        self,
        account: Account,
        work_session_id: str,
        filename: str,
        data: bytes,
        idempotency_key: str,
        source_occurred_at: datetime | str | None = None,
        *,
        archive_mode: str = "text",
        client_recording: bool = False,
    ) -> dto.ImportJob:
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise AppError(
                422, dto.ErrorCode.INVALID_CONTENT, "Нужен ключ повторяемости"
            )
        if client_recording:
            if account.role != dto.Role.MANAGER:
                raise forbidden()
            idempotency_key = (
                f"{RECORDING_KEY_PREFIX}{account.manager_id}:{idempotency_key}"
            )
        else:
            self.policy.require_supervisor(account)
            if idempotency_key.startswith(RECORDING_KEY_PREFIX):
                raise AppError(
                    422, dto.ErrorCode.INVALID_CONTENT, "Недопустимый ключ импорта"
                )
        with self.store.lock:
            self.policy.session(account, work_session_id)
        if len(data) > self.max_upload_bytes:
            raise AppError(
                413, dto.ErrorCode.PAYLOAD_TOO_LARGE, "Файл превышает допустимый размер"
            )
        try:
            idempotency_key.encode("utf-8")
            filename.encode("utf-8")
        except UnicodeEncodeError:
            raise AppError(
                422,
                dto.ErrorCode.INVALID_CONTENT,
                "Некорректный ключ или имя материала",
            ) from None
        try:
            occurred = (
                source_time(source_occurred_at)
                if source_occurred_at is not None
                else None
            )
        except ImportSourceError:
            raise AppError(
                422, dto.ErrorCode.INVALID_CONTENT, "Нужно время с часовым поясом"
            ) from None
        context = [
            work_session_id,
            filename,
            occurred.isoformat() if occurred else None,
            self.checklist_version,
        ]
        is_archive = filename.lower().endswith(".zip")
        if is_archive:
            context.append(archive_mode)
        body_hash = sha256(data)
        body_hash.update(b"\0" + json.dumps(context).encode())
        fingerprint = body_hash.hexdigest()
        with self.store.condition:
            pending = self._admitting.get(idempotency_key)
            if pending is not None:
                if pending != fingerprint:
                    raise conflict()
                if not self.store.condition.wait_for(
                    lambda: idempotency_key not in self._admitting,
                    timeout=self.source_wait_timeout,
                ):
                    raise AppError(
                        503, dto.ErrorCode.SOURCE_UNAVAILABLE, "Импорт ещё принимается"
                    )
            existing = self._existing(account, idempotency_key, fingerprint)
            if existing is not None:
                return self._dto(existing)
            session = self._open_session(account, work_session_id)
            if client_recording and (
                occurred is None
                or not session.started_at
                <= occurred
                < day_bounds(work_date(session.started_at))[1]
                or occurred > aware_utc(self.clock.now())
            ):
                raise AppError(
                    422, dto.ErrorCode.INVALID_CONTENT, "Время записи вне смены"
                )
            if self._closed:
                raise AppError(
                    503, dto.ErrorCode.SOURCE_UNAVAILABLE, "Импорт остановлен"
                )
            if not self._admissions.acquire(blocking=False):
                raise AppError(
                    503,
                    dto.ErrorCode.SOURCE_UNAVAILABLE,
                    "Импорт занят, повторите запрос",
                )
            self._admitting[idempotency_key] = fingerprint
        try:
            return self._parse_and_accept(
                account,
                work_session_id,
                filename,
                data,
                idempotency_key,
                occurred,
                fingerprint,
                archive_mode if is_archive else None,
                client_recording,
            )
        finally:
            with self.store.condition:
                del self._admitting[idempotency_key]
                self._admissions.release()
                self.store.condition.notify_all()

    def _parse_and_accept(
        self,
        account,
        work_session_id,
        filename,
        data,
        idempotency_key,
        occurred,
        fingerprint,
        archive_mode,
        client_recording,
    ) -> dto.ImportJob:
        try:
            if archive_mode is not None:
                from .archive import unpack_visits

                data = unpack_visits(
                    data, occurred, mode=archive_mode, transcriber=self._transcriber
                )
                filename = "archive.json"
            parsed = parse_upload(
                filename,
                data,
                occurred,
                self._transcriber,
                max_bytes=self.max_upload_bytes,
                max_segments=self.max_segments,
                recording_key=idempotency_key if client_recording else None,
            )
        except ImportSourceError as error:
            code = {
                413: dto.ErrorCode.PAYLOAD_TOO_LARGE,
                415: dto.ErrorCode.UNSUPPORTED_MEDIA_TYPE,
            }.get(error.status, dto.ErrorCode.INVALID_CONTENT)
            raise AppError(error.status, code, error.message) from None
        with self._admission_transaction():
            self.policy.session(account, work_session_id)
            existing = self._existing(account, idempotency_key, fingerprint)
            if existing is not None:
                return self._dto(existing)
            session = self._open_session(account, work_session_id)
            if self._closed:
                raise AppError(
                    503, dto.ErrorCode.SOURCE_UNAVAILABLE, "Импорт остановлен"
                )
            accepted = aware_utc(self.clock.now())
            end = session.ended_at or day_bounds(work_date(session.started_at))[1]
            errors = deepcopy(parsed.errors)
            states = []
            claims = {}
            for segment in parsed.segments:
                if (
                    not session.started_at <= segment.occurred_at < end
                    or segment.occurred_at > accepted
                ):
                    errors.append(
                        dto.ImportSegmentError(
                            segment_key=segment.segment_key,
                            code="outside_session",
                            message="Время визита вне интервала сессии.",
                            retryable=False,
                        )
                    )
                    continue
                digest = self._segment_fingerprint(segment)
                prior = self.store._sources.get(segment.source_message_id)
                existing_dialogue = self.repository.find_dialogue_by_source(
                    segment.source_message_id
                )
                if prior is not None:
                    if (
                        prior.work_session_id != session.id
                        or prior.fingerprint != digest
                    ):
                        raise conflict()
                    dialogue_id = prior.dialogue_id
                elif existing_dialogue is not None:
                    if (
                        existing_dialogue.work_session_id != session.id
                        or existing_dialogue.occurred_at != segment.occurred_at
                        or existing_dialogue.transcript != segment.transcript
                        or [r.model_dump() for r in existing_dialogue.replies]
                        != segment.normalized_transcript.model_dump()["replies"]
                        or (
                            segment.category is not None
                            and segment.category != existing_dialogue.category
                        )
                        or (
                            segment.outcome != dto.Outcome.UNDETERMINED
                            and segment.outcome != existing_dialogue.outcome
                        )
                    ):
                        raise conflict()
                    dialogue_id = existing_dialogue.id
                else:
                    dialogue_id = self.repository.next_id("dialogues")
                claims[segment.source_message_id] = _SourceClaim(
                    session.id, digest, dialogue_id
                )
                states.append(ImportSegmentState(deepcopy(segment), dialogue_id))
            job_id = f"import-{self.store._counter + 1}"
            entry = ImportJobState(
                id=job_id,
                idempotency_key=idempotency_key,
                fingerprint=fingerprint,
                work_session_id=session.id,
                manager_id=session.manager_id,
                work_date=work_date(session.started_at),
                accepted_at=accepted,
                detected_segments=parsed.detected_segments,
                segments=states,
                parse_errors=errors,
                client_recording=client_recording,
            )
            # A real source row proves a strict upper bound for every pending
            # segment. Under this same atomic lock, close can succeed only at
            # ended_at > max(occurred_at), including equal/frozen clock instants.
            boundary_attrs = None
            if states:
                boundary = max(states, key=lambda state: state.segment.occurred_at)
                boundary_attrs = self._source_attributes(boundary)
                if boundary.dialogue_id not in self.repository.snapshot().dialogues:
                    self.repository.insert(self._dialogue_record(entry, boundary, None))
            result = self._dto(entry)
            self.store._counter += 1
            self.store._sources.update(claims)
            self.store._keys[idempotency_key] = job_id
            self.store._jobs[job_id] = entry
            if boundary_attrs is not None:
                self._attributes[boundary_attrs.dialogue_id] = boundary_attrs
            self.store.condition.notify_all()
            return result

    @contextmanager
    def _admission_transaction(self):
        with self.repository.atomic():
            yield

    def _authorized_job(self, account: Account, job_id: str) -> ImportJobState:
        entry = self.store._jobs.get(job_id)
        if entry is None or (
            account.role == dto.Role.MANAGER and not entry.client_recording
        ):
            raise not_found()
        self.policy.session(account, entry.work_session_id)
        return entry

    def get(self, account: Account, job_id: str) -> dto.ImportJob:
        with self.store.lock:
            return self._dto(self._authorized_job(account, job_id))

    def retry(
        self, account: Account, job_id: str, *, refine_needs_review: bool = False
    ) -> dto.ImportJob:
        self.policy.require_supervisor(account)
        with self.store.lock:
            entry = self._authorized_job(account, job_id)
            if entry.running or entry.status in {
                dto.ImportStatus.QUEUED,
                dto.ImportStatus.PROCESSING,
            }:
                return self._dto(entry)
            snap = self.repository.snapshot()
            by_dialogue = {a.dialogue_id: a for a in snap.dialogue_analyses.values()}
            changed = False
            for state in entry.segments:
                prior = by_dialogue.get(state.dialogue_id)
                refine = (
                    refine_needs_review
                    and state.status == "completed"
                    and prior is not None
                    and prior.status == dto.StoredAnalysisStatus.NEEDS_REVIEW
                    and not any(
                        s.analysis_id == prior.id for s in snap.summary_sources.values()
                    )
                )
                if (
                    state.status == "failed"
                    and state.error is not None
                    and state.error.retryable
                ) or refine:
                    state.status = "queued"
                    state.error = None
                    state.refine = refine
                    changed = True
            if changed:
                entry.status = dto.ImportStatus.QUEUED
                self.store.condition.notify_all()
            return self._dto(entry)

    def _analysis_for(self, dialogue_id: str) -> DialogueAnalysisRecord | None:
        return next(
            (
                a
                for a in self.repository.snapshot().dialogue_analyses.values()
                if a.dialogue_id == dialogue_id
            ),
            None,
        )

    def _analyse(
        self, segment: ParsedSegment, dialogue_id: str, session_id: str
    ) -> ValidatedAnalysisProjection:
        value = self._provider_call(
            lambda: self.analysis_adapter.analyze(
                deepcopy(segment),
                visit_id=dialogue_id,
                shift_id=session_id,
                checklist_version=self.checklist_version,
            ),
            self.analysis_timeout,
        )
        if (
            not isinstance(value, ValidatedAnalysisProjection)
            or not isinstance(value.full_report, TxtAnalysis)
            or not isinstance(value.metadata, AnalysisMetadata)
            or not isinstance(value.guideline_snapshot, ChecklistConfig)
        ):
            raise ValueError("Invalid analysis adapter result")
        if (
            self.checklist_version is not None
            and value.guideline_snapshot.version != self.checklist_version
        ):
            raise ValueError("Analysis adapter ignored the requested rubric")
        return validate_analysis_projection(
            value.report,
            segment,
            visit_id=dialogue_id,
            shift_id=session_id,
            expected_model_id=value.metadata.model_id,
            expected_prompt_version=value.metadata.prompt_version,
            expected_snapshot=value.guideline_snapshot,
            demo=value.metadata.demo,
        )

    def _source_attributes(self, state: ImportSegmentState) -> DialogueAttributes:
        attrs = DialogueAttributes(
            dialogue_id=state.dialogue_id,
            client_type=state.segment.client_type,
        )
        if (
            state.dialogue_id in self._attributes
            and self._attributes[state.dialogue_id] != attrs
        ):
            raise conflict()
        return attrs

    @staticmethod
    def _dialogue_record(
        entry: ImportJobState,
        state: ImportSegmentState,
        projection: ValidatedAnalysisProjection | None,
    ) -> DialogueRecord:
        return DialogueRecord(
            id=state.dialogue_id,
            work_session_id=entry.work_session_id,
            source_message_id=state.segment.source_message_id,
            occurred_at=state.segment.occurred_at,
            received_at=entry.accepted_at,
            category=projection.category if projection else state.segment.category,
            outcome=projection.outcome if projection else state.segment.outcome,
            transcript=state.segment.transcript,
            replies=tuple(
                dto.Reply.model_validate(r.model_dump()) for r in state.segment.replies
            ),
        )

    def _persist(
        self,
        entry: ImportJobState,
        state: ImportSegmentState,
        projection: ValidatedAnalysisProjection | None,
    ) -> None:
        with self.repository.atomic():
            snap = self.repository.snapshot()
            dialogue = snap.dialogues.get(state.dialogue_id)
            attrs = self._source_attributes(state)
            if dialogue is None:
                dialogue = self._dialogue_record(entry, state, projection)
                self.repository.insert(dialogue)
            if projection is not None:
                prior = self._analysis_for(dialogue.id)
                analysis_id = (
                    prior.id if prior else self.repository.next_id("dialogue_analyses")
                )
                record = DialogueAnalysisRecord(
                    id=analysis_id,
                    dialogue_id=dialogue.id,
                    status=projection.status,
                    checklist_completed_count=projection.checklist_completed_count,
                    report=projection.full_report,
                    client_feedback=(
                        ClientFeedback.model_validate(
                            projection.client_feedback.model_dump()
                        )
                        if projection.client_feedback
                        else None
                    ),
                    model_name=projection.metadata.model_id,
                    prompt_version=projection.metadata.prompt_version,
                    guideline_snapshot=GuidelineSnapshot.model_validate(
                        projection.guideline_snapshot.model_dump()
                    ),
                    created_at=aware_utc(self.clock.now()),
                )
                findings = [
                    AnalysisFindingRecord(
                        id=self.repository.next_id("analysis_findings"),
                        analysis_id=analysis_id,
                        kind=f.kind,
                        title=f.title,
                        description=f.description,
                        recommendation=f.recommendation,
                        guideline_item=f.guideline_item,
                        evidence_ids=tuple(q.reply_id for q in f.evidence),
                        evidence_quotes=tuple(f.evidence),
                        evidence_basis=f.evidence_basis,
                        verification_state=f.verification_state,
                    )
                    for f in projection.findings
                ]
                self.repository.save_analysis(record, findings)
            self._attributes[dialogue.id] = deepcopy(attrs)

    def process(self, job_id: str) -> None:
        with self.store.lock:
            entry = self.store._jobs.get(job_id)
            if entry is None:
                raise not_found()
            if entry.running or entry.status != dto.ImportStatus.QUEUED:
                return
            entry.running = True
            entry.status = dto.ImportStatus.PROCESSING
            self.store.condition.notify_all()
        finished = False
        try:
            for state in entry.segments:
                with self.store.condition:
                    if state.status != "queued":
                        continue
                    deadline = monotonic() + self.source_wait_timeout
                    while state.segment.source_message_id in self.store._busy_sources:
                        remaining = deadline - monotonic()
                        if remaining <= 0:
                            break
                        self.store.condition.wait(remaining)
                    if state.segment.source_message_id in self.store._busy_sources:
                        state.status = "failed"
                        state.error = self._error(state, "source_busy", True)
                        continue
                    self.store._busy_sources.add(state.segment.source_message_id)
                    state.status = "processing"
                error: dto.ImportSegmentError | None = self._error(
                    state, "processing_failed", True
                )
                projection = None
                persisted = False
                try:
                    with self.store.lock:
                        prior = self._analysis_for(state.dialogue_id)
                    error = None
                    if prior is None or (
                        state.refine
                        and prior.status != dto.StoredAnalysisStatus.COMPLETED
                    ):
                        try:
                            projection = self._analyse(
                                state.segment, state.dialogue_id, entry.work_session_id
                            )
                        except ValueError:
                            error = self._error(state, "invalid_analysis", False)
                        except _ProviderFailure:
                            error = self._error(state, "analysis_unavailable", True)
                    try:
                        self._persist(entry, state, projection)
                    except (AppError, ValueError):
                        error = self._error(state, "analysis_write_conflict", False)
                        self._persist(entry, state, None)
                    except (OSError, RuntimeError):
                        error = self._error(state, "analysis_write_unavailable", True)
                        self._persist(entry, state, None)
                    persisted = True
                finally:
                    with self.store.condition:
                        if not persisted and error is None:
                            error = self._error(state, "processing_failed", True)
                        self.store._busy_sources.discard(
                            state.segment.source_message_id
                        )
                        state.error = error
                        state.status = "failed" if error else "completed"
                        self.store.condition.notify_all()
            finished = True
        finally:
            with self.store.condition:
                if not finished:
                    for state in entry.segments:
                        if state.status in {"queued", "processing"}:
                            state.status = "failed"
                            state.error = self._error(state, "processing_failed", True)
                entry.running = False
                failed = len(entry.parse_errors) + sum(
                    s.status == "failed" for s in entry.segments
                )
                completed = sum(s.status == "completed" for s in entry.segments)
                entry.status = (
                    dto.ImportStatus.PARTIAL
                    if failed and completed
                    else dto.ImportStatus.FAILED
                    if failed
                    else dto.ImportStatus.COMPLETED
                )
                self.store.condition.notify_all()

    @staticmethod
    def _error(
        state: ImportSegmentState, code: str, retryable: bool
    ) -> dto.ImportSegmentError:
        return dto.ImportSegmentError(
            segment_key=state.segment.segment_key,
            code=code,
            message="Не удалось обработать сегмент.",
            retryable=retryable,
        )

    def status_for_dialogue(self, dialogue_id: str) -> dto.AnalysisStatus:
        with self.store.lock:
            prior = self._analysis_for(dialogue_id)
            if prior is not None:
                return dto.AnalysisStatus(prior.status.value)
            states = [
                s.status
                for j in self.store._jobs.values()
                for s in j.segments
                if s.dialogue_id == dialogue_id
            ]
            for status in ("processing", "queued", "failed"):
                if status in states:
                    return dto.AnalysisStatus(status)
            return dto.AnalysisStatus.NOT_ANALYZED

    def _dto(self, entry: ImportJobState) -> dto.ImportJob:
        snap = self.repository.snapshot()
        accepted_status = {
            analysis.dialogue_id: dto.AnalysisStatus(analysis.status.value)
            for analysis in snap.dialogue_analyses.values()
        }
        return dto.ImportJob(
            id=entry.id,
            status=entry.status,
            work_session_id=entry.work_session_id,
            detected_segments=entry.detected_segments,
            completed_segments=sum(s.status == "completed" for s in entry.segments),
            failed_segments=len(entry.parse_errors)
            + sum(s.status == "failed" for s in entry.segments),
            dialogues=[
                dto.ImportDialogue(
                    segment_key=s.segment.segment_key,
                    dialogue_id=s.dialogue_id,
                    analysis_status=accepted_status.get(
                        s.dialogue_id,
                        dto.AnalysisStatus(s.status)
                        if s.status != "completed"
                        else dto.AnalysisStatus.NOT_ANALYZED,
                    ),
                )
                for s in entry.segments
                if s.dialogue_id in snap.dialogues
            ],
            errors=deepcopy(entry.parse_errors)
            + [deepcopy(s.error) for s in entry.segments if s.error is not None],
        )

    def attributes(self) -> Mapping[str, DialogueAttributes]:
        with self.store.lock:
            return MappingProxyType(deepcopy(self._attributes))

    def accepted_jobs(
        self, manager_id: str, value: date, accepted_before: datetime
    ) -> tuple[str, ...]:
        cutoff = aware_utc(accepted_before)
        with self.store.lock:
            return tuple(
                j.id
                for j in self.store._jobs.values()
                if j.manager_id == manager_id
                and j.work_date == value
                and j.accepted_at <= cutoff
            )

    def pending_for_day(
        self, manager_id: str, value: date, cutoff: datetime
    ) -> tuple[str, ...]:
        with self.store.lock:
            return tuple(
                key
                for key in self.accepted_jobs(manager_id, value, cutoff)
                if self.store._jobs[key].status not in TERMINAL
            )

    def wait_for_day(
        self, manager_id: str, value: date, cutoff: datetime, timeout: float
    ) -> bool:
        if not isfinite(timeout) or timeout < 0:
            raise ValueError("Nonnegative timeout required")
        deadline = monotonic() + timeout
        with self.store.condition:
            selected = self.accepted_jobs(manager_id, value, cutoff)
            while any(self.store._jobs[key].status not in TERMINAL for key in selected):
                remaining = deadline - monotonic()
                if remaining <= 0:
                    return False
                self.store.condition.wait(remaining)
            return True

    def start_workers(self, max_workers: int = 2) -> None:
        with self.store.lock:
            if self._closed:
                raise RuntimeError("Import service is closed")
            if self._executor is None:
                self._executor = ThreadPoolExecutor(
                    max_workers=max_workers, thread_name_prefix="signal-import"
                )
                self._owns_executor = True

    def schedule(self, job_id: str) -> Future[None]:
        with self.store.lock:
            if self._closed or self._executor is None:
                raise RuntimeError(
                    "Start workers or inject an executor before scheduling"
                )
            if job_id not in self.store._jobs:
                raise not_found()
            return self._executor.submit(self.process, job_id)

    def close(self, *, wait: bool = False) -> None:
        with self.store.lock:
            self._closed = True
            executor = self._executor if self._owns_executor else None
        if executor is not None:
            executor.shutdown(wait=wait, cancel_futures=True)
        self._providers.shutdown(wait=wait, cancel_futures=True)

    def stop(self, *, wait: bool = False) -> None:
        self.close(wait=wait)
