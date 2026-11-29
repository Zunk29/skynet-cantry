"""Public eight-table records; SQL names, strict string BIGINTs, no SQL adapter."""

from __future__ import annotations

from datetime import datetime
from typing import Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    field_validator,
    model_validator,
)

from ..presentation import TxtAnalysis
from . import dto
from .clock import day_bounds, week_bounds, work_date


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, validate_default=True)

    @field_validator("*")
    @classmethod
    def bigint_range(cls, value: object, info) -> object:
        if info.field_name in {
            "id",
            "manager_id",
            "location_id",
            "work_session_id",
            "dialogue_id",
            "analysis_id",
            "summary_id",
        } and isinstance(value, str):
            if value.isdecimal() and int(value) > 2**63 - 1:
                raise ValueError("ID exceeds signed BIGINT")
        return value


class LocationRecord(Record):
    id: dto.BigIntId
    settlement: dto.Text
    district: dto.Text | None = None


class ManagerRecord(Record):
    id: dto.BigIntId
    external_id: dto.Text | None = None
    name: dto.Text
    is_active: bool = True


class WorkSessionRecord(Record):
    id: dto.BigIntId
    manager_id: dto.BigIntId
    location_id: dto.BigIntId
    mobile_office_id: dto.Text
    started_at: AwareDatetime
    ended_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def interval(self) -> Self:
        if self.ended_at is not None and self.ended_at < self.started_at:
            raise ValueError("Session ends before start")
        return self


class DialogueRecord(Record):
    id: dto.BigIntId
    work_session_id: dto.BigIntId
    source_message_id: dto.Text
    occurred_at: AwareDatetime
    received_at: AwareDatetime
    category: dto.Category | None
    outcome: dto.Outcome
    external_client_id: dto.Text | None = None
    external_application_id: dto.Text | None = None
    transcript: dto.Text
    replies: tuple[dto.Reply, ...]

    @model_validator(mode="after")
    def classification(self) -> Self:
        allowed: dict[dto.Category | None, set[dto.Outcome]] = {
            dto.Category.GREEN: {dto.Outcome.APPLICATION_CREATED},
            dto.Category.GRAY: {dto.Outcome.OTHER},
            dto.Category.RED: {
                dto.Outcome.APPLICATION_DECLINED,
                dto.Outcome.CONTRACT_TERMINATION,
            },
        }
        if self.outcome != dto.Outcome.UNDETERMINED and self.outcome not in allowed.get(
            self.category, set()
        ):
            raise ValueError("Invalid category/outcome")
        if not self.replies or len({r.id for r in self.replies}) != len(self.replies):
            raise ValueError("Unique nonempty replies required")
        return self


class GuidelineCriterion(Record):
    id: dto.Text
    title: dto.Text
    rubric: dto.Text


class GuidelineSnapshot(Record):
    version: dto.Text
    criteria: tuple[GuidelineCriterion, ...]

    @model_validator(mode="after")
    def unique(self) -> Self:
        if not self.criteria or len({c.id for c in self.criteria}) != len(
            self.criteria
        ):
            raise ValueError("Unique nonempty criteria required")
        return self


class ClientFeedback(Record):
    question_ids: tuple[dto.ReplyId, ...]
    answer_ids: tuple[dto.ReplyId, ...]
    answer_quote: dto.Text | None

    @model_validator(mode="after")
    def feedback(self) -> Self:
        if not self.question_ids or bool(self.answer_ids) != bool(self.answer_quote):
            raise ValueError("Feedback requires question and consistent answer")
        return self


class DialogueAnalysisRecord(Record):
    id: dto.BigIntId
    dialogue_id: dto.BigIntId
    status: dto.StoredAnalysisStatus
    checklist_completed_count: dto.Count | None
    report: TxtAnalysis
    client_feedback: ClientFeedback | None = None
    model_name: dto.Text
    prompt_version: dto.Text
    guideline_snapshot: GuidelineSnapshot
    created_at: AwareDatetime

    @model_validator(mode="after")
    def report_consistency(self) -> Self:
        # Context-sensitive core validators are deliberately rerun, not model_validate
        # on an existing instance (which would silently skip them).
        report = TxtAnalysis.from_payload(self.report.model_dump(mode="json"))
        if self.status == dto.StoredAnalysisStatus.COMPLETED:
            if self.checklist_completed_count is None:
                raise ValueError("Completed analysis requires count")
            if report.result.status == "needs_review":
                raise ValueError("Review report cannot be accepted as completed")
        met = sum(item.status == "met" for item in report.checklist_for_display)
        if self.checklist_completed_count is not None:
            if self.checklist_completed_count != met:
                raise ValueError("Checklist count differs from report")
        payload = report.result.model_dump(mode="json")
        snapshot = self.guideline_snapshot.model_dump(mode="json")
        # JSON tuples serialize as arrays; preserve the entire core snapshot.
        if payload["checklist_config"] != snapshot:
            raise ValueError("Guideline snapshot differs from report")
        if self.model_name != report.result.model_id:
            raise ValueError("Model metadata differs from report")
        if self.prompt_version != report.result.prompt_version:
            raise ValueError("Prompt metadata differs from report")
        if (
            self.checklist_completed_count is not None
            and self.checklist_completed_count < 0
        ):
            raise ValueError("Checklist count must be nonnegative")
        return self


class AnalysisFindingRecord(Record):
    id: dto.BigIntId
    analysis_id: dto.BigIntId
    kind: dto.FindingKind
    title: dto.Text
    description: dto.Text
    recommendation: dto.Text | None = None
    guideline_item: dto.Text | None
    evidence_ids: tuple[dto.ReplyId, ...]
    evidence_quotes: tuple[dto.Evidence, ...]
    evidence_basis: dto.EvidenceBasis
    verification_state: dto.VerificationState

    @model_validator(mode="after")
    def evidence(self) -> Self:
        dto.Finding(
            kind=self.kind,
            title=self.title,
            description=self.description,
            recommendation=self.recommendation,
            guideline_item=self.guideline_item,
            evidence_basis=self.evidence_basis,
            verification_state=self.verification_state,
            evidence=list(self.evidence_quotes),
        )
        if tuple(q.reply_id for q in self.evidence_quotes) != self.evidence_ids:
            raise ValueError("Evidence IDs and quotes differ")
        if len(set(self.evidence_ids)) != len(self.evidence_ids):
            raise ValueError("Duplicate evidence")
        return self


class SummaryRecord(Record):
    id: dto.BigIntId
    type: dto.SummaryType
    manager_id: dto.BigIntId | None = None
    location_id: dto.BigIntId | None = None
    period_start: AwareDatetime
    period_end: AwareDatetime
    status: dto.SummaryStatus = dto.SummaryStatus.PENDING
    content: dto.DailySummary | dto.WeeklySummary | None = None
    model_name: dto.Text
    prompt_version: dto.Text
    created_at: AwareDatetime
    completed_at: AwareDatetime | None = None
    error_message: dto.Text | None = None

    @property
    def key(self) -> tuple[dto.SummaryType, str | None, datetime, datetime]:
        return (
            self.type,
            self.manager_id or self.location_id,
            self.period_start,
            self.period_end,
        )

    @model_validator(mode="after")
    def constraints(self) -> Self:
        daily = self.type == dto.SummaryType.MANAGER_DAILY
        if daily != (self.manager_id is not None) or daily == (
            self.location_id is not None
        ):
            raise ValueError("Summary requires exactly its type's owner")
        bounds = (day_bounds if daily else week_bounds)(work_date(self.period_start))
        if (self.period_start, self.period_end) != bounds:
            raise ValueError("Summary period must follow Moscow calendar")
        if self.status == dto.SummaryStatus.COMPLETED:
            expected = dto.DailySummary if daily else dto.WeeklySummary
            if not isinstance(self.content, expected) or self.completed_at is None:
                raise ValueError("Completed summary requires typed content and time")
            content = self.content
            if (
                content.id != self.id
                or content.period_start != self.period_start
                or content.period_end != self.period_end
                or content.completed_at != self.completed_at
            ):
                raise ValueError("Summary content metadata differs")
            if isinstance(content, dto.DailySummary):
                if content.manager_id != self.manager_id:
                    raise ValueError("Summary manager differs")
                if content.work_date != work_date(self.period_start):
                    raise ValueError("Summary date differs")
            elif content.location_id != self.location_id:
                raise ValueError("Summary location differs")
        elif self.content is not None or self.completed_at is not None:
            raise ValueError("Unpublished summary cannot contain result")
        if self.status == dto.SummaryStatus.FAILED and not self.error_message:
            raise ValueError("Failed summary requires safe error")
        return self


class SummarySourceRecord(Record):
    summary_id: dto.BigIntId
    analysis_id: dto.BigIntId
