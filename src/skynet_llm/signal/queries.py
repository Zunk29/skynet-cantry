"""Authorized dialogue reads; a missing analysis is never a negative assessment."""

from __future__ import annotations

from collections.abc import Callable, Mapping

from . import dto
from .catalog import AccessPolicy, Account
from .domain import DialogueRecord
from .ports import DialogueAttributes, Repository, RepositorySnapshot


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
            )
