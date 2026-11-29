"""Public contracts for storage, clocks and separate deterministic sources."""

from __future__ import annotations

from _thread import RLock
from collections.abc import Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import date
from typing import Generic, Literal, Protocol, TypeVar

from pydantic import AwareDatetime

from . import dto
from .clock import Clock as Clock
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

TableName = Literal[
    "locations",
    "managers",
    "work_sessions",
    "dialogues",
    "dialogue_analyses",
    "analysis_findings",
    "summaries",
    "summary_sources",
]


@dataclass(frozen=True)
class RepositorySnapshot:
    """Detached values and read-only mappings; nested report/DTO data is deep-copied."""

    locations: Mapping[str, LocationRecord]
    managers: Mapping[str, ManagerRecord]
    work_sessions: Mapping[str, WorkSessionRecord]
    dialogues: Mapping[str, DialogueRecord]
    dialogue_analyses: Mapping[str, DialogueAnalysisRecord]
    analysis_findings: Mapping[str, AnalysisFindingRecord]
    summaries: Mapping[str, SummaryRecord]
    summary_sources: Mapping[tuple[str, str], SummarySourceRecord]
    finalised_days: frozenset[tuple[str, date]]


class Repository(Protocol):
    @property
    def lock(self) -> RLock: ...
    def atomic(self) -> AbstractContextManager[None]: ...
    def snapshot(self) -> RepositorySnapshot: ...
    def next_id(self, table: TableName) -> str: ...
    def insert(self, record: Record) -> Record: ...
    def update_manager(self, record: ManagerRecord) -> None: ...
    def update_session(self, record: WorkSessionRecord) -> WorkSessionRecord: ...
    def find_dialogue_by_source(
        self, source_message_id: str
    ) -> DialogueRecord | None: ...
    def save_analysis(
        self, record: DialogueAnalysisRecord, findings: Sequence[AnalysisFindingRecord]
    ) -> DialogueAnalysisRecord: ...
    def reserve_summary(self, record: SummaryRecord) -> SummaryRecord: ...
    def update_summary(self, record: SummaryRecord) -> SummaryRecord: ...
    def publish_summary(
        self,
        summary_id: str,
        content: dto.DailySummary | dto.WeeklySummary,
        analysis_ids: Sequence[str],
    ) -> SummaryRecord: ...
    def finalise_day(self, manager_id: str, value: date) -> None: ...
    def delete(self, table: TableName, record_id: str) -> None: ...


class DialogueAttributes(Record):
    dialogue_id: dto.BigIntId
    client_type: dto.ClientType = dto.ClientType.UNKNOWN
    reason_code: dto.Text = "unknown"
    topic_code: dto.Text = "unknown"


class ApplicationEvent(Record):
    external_application_id: dto.Text
    origin_dialogue_id: dto.BigIntId
    registered_at: AwareDatetime


class ActivationEvent(Record):
    external_application_id: dto.Text
    activated_at: AwareDatetime


class DisconnectionEvent(Record):
    subscriber_id: dto.Text
    origin_dialogue_id: dto.BigIntId
    disconnected_at: AwareDatetime
    reason_code: dto.Text = "unknown"


EventT = TypeVar("EventT")


@dataclass(frozen=True)
class Source(Generic[EventT]):
    records: tuple[EventT, ...] = ()
    available: bool = True
    partial: bool = False

    @property
    def coverage(self) -> dto.Coverage:
        if not self.available:
            return dto.Coverage.UNAVAILABLE
        return dto.Coverage.PARTIAL if self.partial else dto.Coverage.COMPLETE


@dataclass(frozen=True)
class CommercialSources:
    attributes: Source[DialogueAttributes]
    applications: Source[ApplicationEvent]
    activations: Source[ActivationEvent]
    disconnections: Source[DisconnectionEvent]

    def validate(self, snapshot: RepositorySnapshot) -> None:
        from .clock import aware_utc

        attributes = {a.dialogue_id: a for a in self.attributes.records}
        if len(attributes) != len(self.attributes.records):
            raise ValueError("Duplicate dialogue attributes")
        if any(key not in snapshot.dialogues for key in attributes):
            raise ValueError("Unknown attributes dialogue")
        applications: dict[str, ApplicationEvent] = {}
        origins: set[str] = set()
        for event in self.applications.records:
            aware_utc(event.registered_at)
            dialogue = snapshot.dialogues.get(event.origin_dialogue_id)
            if (
                dialogue is None
                or dialogue.external_application_id != event.external_application_id
                or event.external_application_id in applications
                or event.origin_dialogue_id in origins
                or attributes.get(event.origin_dialogue_id) is None
                or attributes[event.origin_dialogue_id].client_type
                != dto.ClientType.NEW
                or event.registered_at < dialogue.occurred_at
            ):
                raise ValueError("Invalid application attribution")
            applications[event.external_application_id] = event
            origins.add(event.origin_dialogue_id)
        for activation in self.activations.records:
            aware_utc(activation.activated_at)
            application = applications.get(activation.external_application_id)
            if (
                application is None
                or activation.activated_at < application.registered_at
            ):
                raise ValueError("Invalid activation attribution")
        for disconnection in self.disconnections.records:
            aware_utc(disconnection.disconnected_at)
            dialogue = snapshot.dialogues.get(disconnection.origin_dialogue_id)
            if dialogue is None or disconnection.disconnected_at < dialogue.occurred_at:
                raise ValueError("Invalid disconnection attribution")
