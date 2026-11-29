"""Authorized collection filters and dialogue projections, before HTTP paging."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import date
from typing import Self

from pydantic import Field, ValidationError, model_validator

from . import dto
from .catalog import AccessPolicy, Account, CatalogService
from .clock import work_date
from .domain import DialogueRecord
from .errors import AppError
from .ports import DialogueAttributes, Repository, RepositorySnapshot
from .work import WorkSessionService


class _ListFilters(dto.DTO):
    """Collection filters intersect; overview/evidence exclusivity does not apply."""

    from_date: date | None = Field(default=None, alias="from")
    to_date: date | None = Field(default=None, alias="to")
    dispatch_id: dto.OpaqueId | None = None
    manager_id: dto.BigIntId | None = None
    assignment_id: dto.OpaqueId | None = None
    location_id: dto.BigIntId | None = None

    @model_validator(mode="after")
    def date_pair(self) -> Self:
        if (self.from_date is None) != (self.to_date is None):
            raise ValueError("from and to must be supplied together")
        if (
            self.from_date is not None
            and self.to_date is not None
            and self.to_date < self.from_date
        ):
            raise ValueError("to must not precede from")
        return self


def _filters(**values) -> _ListFilters:
    try:
        return _ListFilters(**values)
    except ValidationError:
        raise AppError(
            400, dto.ErrorCode.INVALID_FILTER, "Некорректные параметры запроса"
        ) from None


def _in_period(value: date, filters: _ListFilters) -> bool:
    # Inclusive local dates equal a half-open Moscow midnight interval. Comparing
    # dates avoids overflowing the next midnight when to == date.max.
    return filters.from_date is None or (
        filters.to_date is not None and filters.from_date <= value <= filters.to_date
    )


class CollectionQueries:
    """Only narrow authorized service results; IDs in filters never grant access."""

    def __init__(
        self,
        repository: Repository,
        catalog: CatalogService,
        work: WorkSessionService,
    ):
        self.repository = repository
        self.catalog = catalog
        self.work = work

    def sessions(
        self,
        account: Account,
        *,
        location_id: str | None = None,
        manager_id: str | None = None,
        assignment_id: str | None = None,
        dispatch_id: str | None = None,
        from_date: date | None = None,
        to_date: date | None = None,
    ) -> dto.WorkSessionList:
        with self.repository.lock:
            collection = self.work.list(account)
            filters = _filters(
                location_id=location_id,
                manager_id=manager_id,
                assignment_id=assignment_id,
                dispatch_id=dispatch_id,
                from_date=from_date,
                to_date=to_date,
            )
            # Membership is the explicit, already authorized assignment relation,
            # never inferred from date, manager, office or a display label.
            assignment_sessions = None
            if filters.assignment_id is not None:
                assignment_sessions = {
                    sid
                    for row in self.catalog.assignments(account).items
                    if row.id == filters.assignment_id
                    for sid in row.work_session_ids
                }
            items = [
                row
                for row in collection.items
                if (
                    filters.location_id is None
                    or row.location_id == filters.location_id
                )
                and (filters.manager_id is None or row.manager_id == filters.manager_id)
                and (
                    filters.dispatch_id is None
                    or row.dispatch_id == filters.dispatch_id
                )
                and (assignment_sessions is None or row.id in assignment_sessions)
                and _in_period(work_date(row.started_at), filters)
            ]
            return collection.model_copy(update={"items": items})

    def assignments(
        self,
        account: Account,
        *,
        dispatch_id: str | None = None,
        manager_id: str | None = None,
        from_date: date | None = None,
        to_date: date | None = None,
    ) -> dto.AssignmentList:
        with self.repository.lock:
            collection = self.catalog.assignments(account)
            filters = _filters(
                dispatch_id=dispatch_id,
                manager_id=manager_id,
                from_date=from_date,
                to_date=to_date,
            )
            schedule = self.catalog.catalog.snapshot()
            items = [
                row
                for row in collection.items
                if (
                    filters.dispatch_id is None
                    or row.dispatch_id == filters.dispatch_id
                )
                and (filters.manager_id is None or row.manager_id == filters.manager_id)
                and _in_period(schedule.dispatches[row.dispatch_id].work_date, filters)
            ]
            return collection.model_copy(update={"items": items})

    def dispatches(
        self,
        account: Account,
        location_id: str,
        *,
        from_date: date | None = None,
        to_date: date | None = None,
    ) -> dto.DispatchList:
        with self.repository.lock:
            # The path location remains a direct object: retain its policy 404.
            collection = self.catalog.dispatches(account, location_id)
            filters = _filters(from_date=from_date, to_date=to_date)
            return collection.model_copy(
                update={
                    "items": [
                        row
                        for row in collection.items
                        if _in_period(row.work_date, filters)
                    ]
                }
            )


class DialogueQueries:
    def __init__(
        self,
        repository: Repository,
        policy: AccessPolicy,
        *,
        attributes: Callable[[], Mapping[str, DialogueAttributes]] | None = None,
        analysis_state: Callable[[str], dto.AnalysisStatus] | None = None,
        topic_label: Callable[[str], str] | None = None,
    ):
        self.repository = repository
        self.policy = policy
        self.attributes = attributes or (lambda: {})
        self.analysis_state = analysis_state or (
            lambda dialogue_id: dto.AnalysisStatus.NOT_ANALYZED
        )
        self.topic_label = topic_label or (
            lambda code: "Тема не определена" if code == "unknown" else code
        )

    def list(
        self, account: Account, session_id: str, *, personal: bool = False
    ) -> dto.DialogueList:
        if personal:
            self.policy.check_account(account)
            if account.role != dto.Role.MANAGER:
                from .errors import forbidden

                raise forbidden()
        else:
            self.policy.require_supervisor(account)
        with self.repository.lock:
            snapshot = self.repository.snapshot()
            self.policy.session(account, session_id, snapshot)
            attributes = self.attributes()
            records = sorted(
                (
                    record
                    for record in snapshot.dialogues.values()
                    if record.work_session_id == session_id
                ),
                key=lambda record: (record.occurred_at, int(record.id)),
                reverse=True,
            )
            return dto.DialogueList(
                items=[self.item(record, snapshot, attributes) for record in records],
                next_cursor=None,
            )

    def item(
        self,
        record: DialogueRecord,
        snapshot: RepositorySnapshot,
        attributes: Mapping[str, DialogueAttributes] | None = None,
    ) -> dto.DialogueListItem:
        """Projection only. Callers must authorize the record before using it."""
        metadata = (self.attributes() if attributes is None else attributes).get(
            record.id
        )
        analysis = next(
            (
                candidate
                for candidate in snapshot.dialogue_analyses.values()
                if candidate.dialogue_id == record.id
            ),
            None,
        )
        state = (
            dto.AnalysisStatus(analysis.status.value)
            if analysis
            else self.analysis_state(record.id)
        )
        if analysis is None and state in {
            dto.AnalysisStatus.COMPLETED,
            dto.AnalysisStatus.NEEDS_REVIEW,
        }:
            state = dto.AnalysisStatus.NOT_ANALYZED
        return dto.DialogueListItem(
            id=record.id,
            work_session_id=record.work_session_id,
            occurred_at=record.occurred_at,
            client_type=metadata.client_type if metadata else dto.ClientType.UNKNOWN,
            category=record.category,
            outcome=record.outcome,
            analysis_status=state,
            number=f"№ {record.id}",
            topic=self.topic_label(metadata.topic_code if metadata else "unknown"),
        )

    def review(self, account: Account, dialogue_id: str) -> dto.DialogueReview:
        with self.repository.lock:
            snapshot = self.repository.snapshot()
            record = self.policy.dialogue(account, dialogue_id, snapshot)
            item = self.item(record, snapshot)
            analysis = next(
                (
                    candidate
                    for candidate in snapshot.dialogue_analyses.values()
                    if candidate.dialogue_id == record.id
                ),
                None,
            )
            checklist = None
            findings: list[dto.Finding] = []
            if analysis is not None:
                replies = {reply.id: reply for reply in record.replies}
                criteria = {
                    criterion.id: criterion
                    for criterion in analysis.guideline_snapshot.criteria
                }
                checklist = dto.Checklist(
                    source_coverage=dto.SourceCoverage(analysis.report.source_coverage),
                    rubric_version=analysis.guideline_snapshot.version,
                    items=[
                        dto.ChecklistItem(
                            id=row.id,
                            rubric_version=analysis.guideline_snapshot.version,
                            label=criteria[row.id].title,
                            status=dto.ChecklistStatus(row.status),
                            evidence=[
                                dto.Evidence(
                                    reply_id=identifier,
                                    role=replies[identifier].role,
                                    text=replies[identifier].text,
                                )
                                for identifier in row.evidence_ids
                            ],
                        )
                        for row in analysis.report.checklist_for_display
                    ],
                )
                findings = [
                    dto.Finding(
                        kind=finding.kind,
                        title=finding.title,
                        description=finding.description,
                        guideline_item=finding.guideline_item,
                        recommendation=finding.recommendation,
                        evidence_basis=finding.evidence_basis,
                        verification_state=finding.verification_state,
                        evidence=list(finding.evidence_quotes),
                    )
                    for finding in sorted(
                        snapshot.analysis_findings.values(), key=lambda row: int(row.id)
                    )
                    if finding.analysis_id == analysis.id
                ]
            return dto.DialogueReview(
                **item.model_dump(),
                replies=list(record.replies),
                checklist=checklist,
                findings=findings,
                client_feedback=(
                    dto.Feedback.model_validate(analysis.client_feedback.model_dump())
                    if analysis and analysis.client_feedback
                    else None
                ),
                recommendations=(
                    [
                        dto.Recommendation(
                            text=analysis.report.result.review.recommendation.text,
                            evidence=[
                                dto.Evidence(
                                    reply_id=ref,
                                    role=replies[ref].role,
                                    text=replies[ref].text,
                                )
                                for ref in analysis.report.result.review.recommendation.evidence_ids
                            ],
                        )
                    ]
                    if analysis
                    and analysis.report.result.review
                    and analysis.report.result.review.recommendation
                    else []
                ),
            )
