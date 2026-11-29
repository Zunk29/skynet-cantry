"""Transactional in-process adapter. No backing dictionary escapes this module."""

from __future__ import annotations

from _thread import RLock
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from copy import deepcopy
from datetime import date
from types import MappingProxyType
from typing import cast

from ..presentation import TxtAnalysis
from . import dto
from .clock import day_bounds, work_date
from .domain import (
    AnalysisFindingRecord,
    DialogueAnalysisRecord,
    DialogueRecord,
    LocationRecord,
    ManagerRecord,
    Record,
    SummaryRecord,
    SummarySourceRecord,
    WorkSessionRecord,
)
from .errors import conflict, forbidden, not_found
from .ports import RepositorySnapshot, TableName

_TYPES: dict[type[Record], TableName] = {
    LocationRecord: "locations",
    ManagerRecord: "managers",
    WorkSessionRecord: "work_sessions",
    DialogueRecord: "dialogues",
    DialogueAnalysisRecord: "dialogue_analyses",
    AnalysisFindingRecord: "analysis_findings",
    SummaryRecord: "summaries",
    SummarySourceRecord: "summary_sources",
}


class MemoryRepository:
    def __init__(self, lock: RLock | None = None):
        self._lock = lock or RLock()
        self._tables: dict[TableName, dict[str | tuple[str, str], Record]] = {
            table: {} for table in _TYPES.values()
        }
        self._counters: dict[TableName, int] = {}
        self._finalised_days: set[tuple[str, date]] = set()

    @property
    def lock(self) -> RLock:
        return self._lock

    @contextmanager
    def atomic(self) -> Iterator[None]:
        """Shared, reentrant lock and rollback, including nested transactions."""
        with self.lock:
            before = deepcopy((self._tables, self._counters, self._finalised_days))
            try:
                yield
            except BaseException:
                self._tables, self._counters, self._finalised_days = before
                raise

    def snapshot(self) -> RepositorySnapshot:
        with self.lock:
            tables = deepcopy(self._tables)
            return RepositorySnapshot(
                locations=cast(
                    dict[str, LocationRecord], MappingProxyType(tables["locations"])
                ),
                managers=cast(
                    dict[str, ManagerRecord], MappingProxyType(tables["managers"])
                ),
                work_sessions=cast(
                    dict[str, WorkSessionRecord],
                    MappingProxyType(tables["work_sessions"]),
                ),
                dialogues=cast(
                    dict[str, DialogueRecord], MappingProxyType(tables["dialogues"])
                ),
                dialogue_analyses=cast(
                    dict[str, DialogueAnalysisRecord],
                    MappingProxyType(tables["dialogue_analyses"]),
                ),
                analysis_findings=cast(
                    dict[str, AnalysisFindingRecord],
                    MappingProxyType(tables["analysis_findings"]),
                ),
                summaries=cast(
                    dict[str, SummaryRecord], MappingProxyType(tables["summaries"])
                ),
                summary_sources=cast(
                    dict[tuple[str, str], SummarySourceRecord],
                    MappingProxyType(tables["summary_sources"]),
                ),
                finalised_days=frozenset(self._finalised_days),
            )

    def next_id(self, table: TableName) -> str:
        if table == "summary_sources" or table not in self._tables:
            raise ValueError("Table has no generated ID")
        with self.lock:
            value = (
                max(
                    self._counters.get(table, 0),
                    max(
                        (
                            int(key)
                            for key in self._tables[table]
                            if isinstance(key, str)
                        ),
                        default=0,
                    ),
                )
                + 1
            )
            if value > 2**63 - 1:
                raise conflict()
            self._counters[table] = value
            return str(value)

    def _copy_record(self, record: Record) -> Record:
        # Rerun local invariants even for instances modified through model_copy.
        payload = record.model_dump(mode="json")
        if isinstance(record, DialogueAnalysisRecord):
            payload["report"] = TxtAnalysis.from_payload(payload["report"])
        return type(record)(**payload)

    def insert(self, record: Record) -> Record:
        """Insert base records only; aggregate writes use dedicated atomic methods."""
        if type(record) not in _TYPES or isinstance(
            record,
            (
                DialogueAnalysisRecord,
                AnalysisFindingRecord,
                SummaryRecord,
                SummarySourceRecord,
            ),
        ):
            raise ValueError("Use aggregate writer for analysis/summary")
        value = self._copy_record(record)
        table = _TYPES[type(value)]
        key = cast(str, getattr(value, "id"))
        with self.atomic():
            if key in self._tables[table]:
                if self._tables[table][key] == value:
                    return deepcopy(value)
                raise conflict()
            if isinstance(value, WorkSessionRecord):
                manager = self.snapshot().managers.get(value.manager_id)
                if (
                    manager is not None
                    and not manager.is_active
                    and value.ended_at is None
                ):
                    raise forbidden()
                if (
                    value.manager_id,
                    work_date(value.started_at),
                ) in self._finalised_days:
                    raise conflict()
            self._tables[table][key] = value
            self._validate()
        return deepcopy(value)

    def update_manager(self, record: ManagerRecord) -> None:
        with self.atomic():
            old = self.snapshot().managers.get(record.id)
            if old is None:
                raise not_found()
            if old.external_id != record.external_id:
                raise conflict()
            self._tables["managers"][record.id] = self._copy_record(record)
            self._validate()

    def update_session(self, record: WorkSessionRecord) -> WorkSessionRecord:
        with self.atomic():
            value = cast(WorkSessionRecord, self._copy_record(record))
            old = self.snapshot().work_sessions.get(value.id)
            if old is None:
                raise not_found()
            if old == value:
                return old
            if old.ended_at is not None or (
                old.model_dump(exclude={"ended_at"})
                != value.model_dump(exclude={"ended_at"})
            ):
                raise conflict()
            if value.ended_at is None:
                raise conflict()
            self._tables["work_sessions"][value.id] = value
            self._validate()
            return deepcopy(value)

    def find_dialogue_by_source(self, source_message_id: str) -> DialogueRecord | None:
        with self.lock:
            return next(
                (
                    d
                    for d in self.snapshot().dialogues.values()
                    if d.source_message_id == source_message_id
                ),
                None,
            )

    def save_analysis(
        self, record: DialogueAnalysisRecord, findings: Sequence[AnalysisFindingRecord]
    ) -> DialogueAnalysisRecord:
        with self.atomic():
            value = cast(DialogueAnalysisRecord, self._copy_record(record))
            snap = self.snapshot()
            existing = next(
                (
                    a
                    for a in snap.dialogue_analyses.values()
                    if a.dialogue_id == value.dialogue_id
                ),
                None,
            )
            if existing:
                if existing.status == dto.StoredAnalysisStatus.COMPLETED:
                    return existing
                if any(
                    source.analysis_id == existing.id
                    for source in snap.summary_sources.values()
                ):
                    raise conflict()
                if value.id != existing.id:
                    raise conflict()
            elif value.id in snap.dialogue_analyses:
                raise conflict()
            normalized = [
                cast(AnalysisFindingRecord, self._copy_record(f)) for f in findings
            ]
            if len({f.id for f in normalized}) != len(normalized):
                raise conflict()
            old_ids = {
                f.id
                for f in snap.analysis_findings.values()
                if f.analysis_id == value.id
            }
            if any(f.analysis_id != value.id for f in normalized):
                raise conflict()
            if any(
                f.id in snap.analysis_findings and f.id not in old_ids
                for f in normalized
            ):
                raise conflict()
            for key in old_ids:
                del self._tables["analysis_findings"][key]
            self._tables["dialogue_analyses"][value.id] = value
            for finding in normalized:
                self._tables["analysis_findings"][finding.id] = finding
            self._validate()
            return deepcopy(value)

    def reserve_summary(self, record: SummaryRecord) -> SummaryRecord:
        with self.atomic():
            value = cast(SummaryRecord, self._copy_record(record))
            if value.status != dto.SummaryStatus.PENDING:
                raise conflict()
            for old in self.snapshot().summaries.values():
                if old.key == value.key:
                    return old
            if value.id in self._tables["summaries"]:
                raise conflict()
            self._tables["summaries"][value.id] = value
            self._validate()
            return deepcopy(value)

    def update_summary(self, record: SummaryRecord) -> SummaryRecord:
        with self.atomic():
            value = cast(SummaryRecord, self._copy_record(record))
            old = self.snapshot().summaries.get(value.id)
            if old is None:
                raise not_found()
            if old == value:
                return old
            transitions = {
                dto.SummaryStatus.PENDING: {
                    dto.SummaryStatus.PROCESSING,
                    dto.SummaryStatus.FAILED,
                },
                dto.SummaryStatus.PROCESSING: {dto.SummaryStatus.FAILED},
                dto.SummaryStatus.FAILED: {dto.SummaryStatus.PENDING},
                dto.SummaryStatus.COMPLETED: set(),
            }
            if value.key != old.key or value.status not in transitions[old.status]:
                raise conflict()
            if value.created_at != old.created_at:
                raise conflict()
            self._tables["summaries"][value.id] = value
            self._validate()
            return deepcopy(value)

    def publish_summary(
        self,
        summary_id: str,
        content: dto.DailySummary | dto.WeeklySummary,
        analysis_ids: Sequence[str],
    ) -> SummaryRecord:
        with self.atomic():
            old = self.snapshot().summaries.get(summary_id)
            if old is None:
                raise not_found()
            if old.status == dto.SummaryStatus.COMPLETED:
                return old
            if old.status not in {
                dto.SummaryStatus.PENDING,
                dto.SummaryStatus.PROCESSING,
            }:
                raise conflict()
            if len(set(analysis_ids)) != len(analysis_ids):
                raise conflict()
            content = type(content).model_validate(content.model_dump(mode="json"))
            value = SummaryRecord(
                **old.model_dump(
                    exclude={"content", "status", "completed_at", "error_message"}
                ),
                content=deepcopy(content),
                status=dto.SummaryStatus.COMPLETED,
                completed_at=content.completed_at,
                error_message=None,
            )
            if isinstance(content, dto.WeeklySummary):
                if set(content.analysis_ids) != set(analysis_ids):
                    raise conflict()
            self._tables["summaries"][summary_id] = value
            for analysis_id in analysis_ids:
                source = SummarySourceRecord(
                    summary_id=summary_id, analysis_id=analysis_id
                )
                self._tables["summary_sources"][(summary_id, analysis_id)] = source
            self._validate()
            return deepcopy(value)

    def finalise_day(self, manager_id: str, value: date) -> None:
        with self.atomic():
            snap = self.snapshot()
            if manager_id not in snap.managers:
                raise not_found()
            sessions = [
                s
                for s in snap.work_sessions.values()
                if s.manager_id == manager_id and work_date(s.started_at) == value
            ]
            if any(s.ended_at is None for s in sessions):
                raise conflict()
            self._finalised_days.add((manager_id, value))

    def delete(self, table: TableName, record_id: str) -> None:
        """NO ACTION: never cascade, and never alter published aggregate sources."""
        with self.atomic():
            if record_id not in self._tables[table]:
                raise not_found()
            if table in {"summary_sources", "summaries"}:
                raise conflict()
            if table == "analysis_findings":
                finding = cast(AnalysisFindingRecord, self._tables[table][record_id])
                if any(
                    s.analysis_id == finding.analysis_id
                    for s in self.snapshot().summary_sources.values()
                ):
                    raise conflict()
            del self._tables[table][record_id]
            self._validate()

    def _validate(self) -> None:
        snap = self.snapshot()
        external = [
            m.external_id for m in snap.managers.values() if m.external_id is not None
        ]
        if len(set(external)) != len(external):
            raise conflict()
        for stored_session in snap.work_sessions.values():
            if (
                stored_session.manager_id not in snap.managers
                or stored_session.location_id not in snap.locations
            ):
                raise conflict()
            # Existing inactive-manager history remains readable.
        keys = [d.source_message_id for d in snap.dialogues.values()]
        if len(set(keys)) != len(keys):
            raise conflict()
        for stored_dialogue in snap.dialogues.values():
            session = snap.work_sessions.get(stored_dialogue.work_session_id)
            if session is None or stored_dialogue.occurred_at < session.started_at:
                raise conflict()
            end = session.ended_at or day_bounds(work_date(session.started_at))[1]
            if stored_dialogue.occurred_at >= end:
                raise conflict()
        dialogues = [a.dialogue_id for a in snap.dialogue_analyses.values()]
        if len(set(dialogues)) != len(dialogues):
            raise conflict()
        for stored_analysis in snap.dialogue_analyses.values():
            dialogue = snap.dialogues.get(stored_analysis.dialogue_id)
            if dialogue is None:
                raise conflict()
            core_replies = stored_analysis.report.result.transcript.replies
            if [r.model_dump() for r in core_replies] != [
                r.model_dump() for r in dialogue.replies
            ]:
                raise conflict()
            feedback = stored_analysis.client_feedback
            if feedback:
                replies = {r.id: r for r in dialogue.replies}
                refs = feedback.question_ids + feedback.answer_ids
                if any(ref not in replies for ref in refs):
                    raise conflict()
                if feedback.answer_quote is not None and not any(
                    feedback.answer_quote in replies[ref].text
                    for ref in feedback.answer_ids
                ):
                    raise conflict()
        for finding in snap.analysis_findings.values():
            analysis = snap.dialogue_analyses.get(finding.analysis_id)
            if analysis is None:
                raise conflict()
            dialogue = snap.dialogues[analysis.dialogue_id]
            replies = {r.id: r for r in dialogue.replies}
            for quote in finding.evidence_quotes:
                reply = replies.get(quote.reply_id)
                if reply is None or (reply.role, reply.text) != (
                    quote.role,
                    quote.text,
                ):
                    raise conflict()
            if finding.guideline_item is not None and finding.guideline_item not in {
                c.id for c in analysis.guideline_snapshot.criteria
            }:
                raise conflict()
            if finding.evidence_basis == dto.EvidenceBasis.ABSENCE_IN_TRANSCRIPT:
                if analysis.report.source_coverage != "complete":
                    raise conflict()
        summary_keys = [s.key for s in snap.summaries.values()]
        if len(set(summary_keys)) != len(summary_keys):
            raise conflict()
        for stored_summary in snap.summaries.values():
            if (
                stored_summary.manager_id is not None
                and stored_summary.manager_id not in snap.managers
            ):
                raise conflict()
            if (
                stored_summary.location_id is not None
                and stored_summary.location_id not in snap.locations
            ):
                raise conflict()
        for source in snap.summary_sources.values():
            summary = snap.summaries.get(source.summary_id)
            analysis = snap.dialogue_analyses.get(source.analysis_id)
            if summary is None or analysis is None:
                raise conflict()
            if summary.status != dto.SummaryStatus.COMPLETED:
                raise conflict()
            dialogue = snap.dialogues[analysis.dialogue_id]
            session = snap.work_sessions[dialogue.work_session_id]
            if not summary.period_start <= dialogue.occurred_at < summary.period_end:
                raise conflict()
            if (
                summary.manager_id is not None
                and summary.manager_id != session.manager_id
            ):
                raise conflict()
            if (
                summary.location_id is not None
                and summary.location_id != session.location_id
            ):
                raise conflict()
