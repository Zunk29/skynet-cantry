"""Deterministic calendar summaries, sealed-day cutoff and atomic publication."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from datetime import date, datetime
from math import isfinite
from time import monotonic
from typing import Protocol

from . import dto
from .catalog import AccessPolicy, Account
from .clock import Clock, aware_utc, day_bounds, week_bounds, work_date
from .domain import (
    DialogueAnalysisRecord,
    DialogueRecord,
    SummaryRecord,
    WorkSessionRecord,
)
from .errors import AppError, conflict, not_found
from .ports import Repository, RepositorySnapshot
from .report_service import ReportsService
from .work import WorkSessionService


class DayWaiter(Protocol):
    """M04 public queue port. No queue internals or lock held by M05."""

    def wait_for_day(
        self, manager_id: str, value: date, cutoff: datetime, timeout: float
    ) -> bool: ...


SummaryBuilder = Callable[
    [SummaryRecord, RepositorySnapshot, datetime], dto.DailySummary | dto.WeeklySummary
]


def summary_job(record: SummaryRecord) -> dto.SummaryJob:
    return dto.SummaryJob(
        id=record.id,
        type=record.type,
        manager_id=record.manager_id,
        location_id=record.location_id,
        period_start=record.period_start,
        period_end=record.period_end,
        status=record.status,
        completed_at=record.completed_at,
        daily_summary=record.content
        if isinstance(record.content, dto.DailySummary)
        else None,
        weekly_summary=record.content
        if isinstance(record.content, dto.WeeklySummary)
        else None,
        error_message=record.error_message,
    )


class SummaryService:
    def __init__(
        self,
        repo: Repository,
        policy: AccessPolicy,
        work: WorkSessionService,
        clock: Clock,
        reports: ReportsService,
        pending_jobs: DayWaiter | None = None,
        *,
        wait_timeout: float = 1.0,
        builder: SummaryBuilder | None = None,
    ) -> None:
        if not isfinite(wait_timeout) or wait_timeout < 0:
            raise ValueError("finite nonnegative wait timeout required")
        self.repo, self.policy, self.work = repo, policy, work
        self.clock, self.reports = clock, reports
        self.pending_jobs, self.wait_timeout, self.builder = (
            pending_jobs,
            wait_timeout,
            builder,
        )

    def _sessions(
        self, account: Account, snap: RepositorySnapshot, record: SummaryRecord
    ) -> tuple[WorkSessionRecord, ...]:
        self.policy.require_supervisor(account)
        self.policy.check_account(account, snap)
        sessions = tuple(
            s
            for s in snap.work_sessions.values()
            if record.period_start <= s.started_at < record.period_end
            and (
                s.manager_id == record.manager_id
                if record.manager_id is not None
                else s.location_id == record.location_id
            )
        )
        if record.manager_id is not None:
            if record.manager_id not in snap.managers or not sessions:
                raise not_found()
        elif record.location_id not in snap.locations or not (
            self.policy.permits_location(account, record.location_id or "") or sessions
        ):
            raise not_found()
        for session in sessions:
            self.policy.session(account, session.id, snap)
            if record.location_id is not None and session.ended_at is None:
                raise conflict()
        return sessions

    def finalize_daily(
        self, account: Account, manager_id: str, day: date
    ) -> dto.SummaryJob:
        start, end = day_bounds(day)
        return self._finalize(
            account, dto.SummaryType.MANAGER_DAILY, manager_id, start, end
        )

    def finalize_weekly(
        self, account: Account, location_id: str, week_start: date
    ) -> dto.SummaryJob:
        self.policy.require_supervisor(account)
        if week_start.weekday() != 0:
            raise AppError(
                400,
                dto.ErrorCode.INVALID_FILTER,
                "Неделя должна начинаться в понедельник",
            )
        start, end = week_bounds(week_start)
        if aware_utc(self.clock.now()) < end:
            raise conflict()
        return self._finalize(
            account, dto.SummaryType.LOCATION_WEEKLY, location_id, start, end
        )

    def _finalize(
        self,
        account: Account,
        kind: dto.SummaryType,
        owner: str,
        start: datetime,
        end: datetime,
    ) -> dto.SummaryJob:
        self.policy.require_supervisor(account)
        # The guard, key reservation and claim are one atomic point. Record
        # created_at is the persisted first cutoff, retained across failed retry.
        with self.repo.atomic():
            snap = self.repo.snapshot()
            key = (kind, owner, start, end)
            existing = next((s for s in snap.summaries.values() if s.key == key), None)
            if existing is not None:
                self.policy.summary(account, existing.id, snap)
                if existing.status != dto.SummaryStatus.FAILED:
                    return summary_job(existing)
                record = SummaryRecord(
                    **{
                        **existing.__dict__,
                        "status": dto.SummaryStatus.PENDING,
                        "error_message": None,
                    }
                )
                self._sessions(account, snap, record)
                record = self.repo.update_summary(record)
            else:
                record = SummaryRecord(
                    id=self.repo.next_id("summaries"),
                    type=kind,
                    manager_id=owner if kind == dto.SummaryType.MANAGER_DAILY else None,
                    location_id=owner
                    if kind == dto.SummaryType.LOCATION_WEEKLY
                    else None,
                    period_start=start,
                    period_end=end,
                    model_name="deterministic-signal",
                    prompt_version="signal-summary-code-v2",
                    created_at=aware_utc(self.clock.now()),
                )
                self._sessions(account, snap, record)
                if record.manager_id is not None:
                    self.work.finalise_day(account, record.manager_id, work_date(start))
                record = self.repo.reserve_summary(record)
            record = self.repo.update_summary(
                SummaryRecord(
                    **{
                        **record.__dict__,
                        "status": dto.SummaryStatus.PROCESSING,
                    }
                )
            )
            sessions = self._sessions(account, self.repo.snapshot(), record)
        try:
            settled = self._wait(record, sessions)
            with self.repo.atomic():
                snap = self.repo.snapshot()
                sessions = self._sessions(account, snap, record)
                dialogues, analyses = self._sources(snap, sessions, record)
                now = aware_utc(self.clock.now())
                content = (
                    self.builder(record, snap, now)
                    if self.builder is not None
                    else self._build(
                        account, record, snap, sessions, dialogues, analyses, now
                    )
                )
                if not settled and content.coverage == dto.Coverage.COMPLETE:
                    content = type(content).model_validate(
                        {
                            **content.model_dump(),
                            "coverage": dto.Coverage.PARTIAL,
                        }
                    )
                published = self.repo.publish_summary(
                    record.id,
                    content,
                    [a.id for a in analyses],
                )
                self.policy.summary(account, published.id, self.repo.snapshot())
                return summary_job(published)
        except Exception as error:
            # Do not expose builder/provider diagnostics or transcripts. ACL
            # failures still return the normal opaque denial, never a job.
            with self.repo.atomic():
                current = self.repo.snapshot().summaries[record.id]
                if current.status != dto.SummaryStatus.COMPLETED:
                    current = self.repo.update_summary(
                        SummaryRecord(
                            **{
                                **current.__dict__,
                                "status": dto.SummaryStatus.FAILED,
                                "error_message": "Не удалось подготовить итог",
                            }
                        )
                    )
                self.policy.summary(account, current.id, self.repo.snapshot())
            if isinstance(error, AppError) and error.status in {403, 404}:
                raise
            return summary_job(current)

    def _wait(
        self, record: SummaryRecord, sessions: tuple[WorkSessionRecord, ...]
    ) -> bool:
        if self.pending_jobs is None:
            return True
        days = sorted({(s.manager_id, work_date(s.started_at)) for s in sessions})
        deadline = monotonic() + self.wait_timeout
        settled = True
        for manager_id, day in days:
            ready = self.pending_jobs.wait_for_day(
                manager_id, day, record.created_at, max(0.0, deadline - monotonic())
            )
            settled = ready and settled
        return settled

    @staticmethod
    def _sources(
        snap: RepositorySnapshot,
        sessions: tuple[WorkSessionRecord, ...],
        record: SummaryRecord,
    ) -> tuple[tuple[DialogueRecord, ...], tuple[DialogueAnalysisRecord, ...]]:
        ids = {s.id for s in sessions}
        dialogues = tuple(
            sorted(
                (
                    d
                    for d in snap.dialogues.values()
                    if d.work_session_id in ids
                    and record.period_start <= d.occurred_at < record.period_end
                    and d.occurred_at <= record.created_at
                ),
                key=lambda d: (d.occurred_at, int(d.id)),
            )
        )
        dialogue_ids = {d.id for d in dialogues}
        analyses = tuple(
            sorted(
                (
                    a
                    for a in snap.dialogue_analyses.values()
                    if a.dialogue_id in dialogue_ids
                ),
                key=lambda a: int(a.id),
            )
        )
        return dialogues, analyses

    def _build(
        self,
        account: Account,
        record: SummaryRecord,
        snap: RepositorySnapshot,
        sessions: tuple[WorkSessionRecord, ...],
        dialogues: tuple[DialogueRecord, ...],
        analyses: tuple[DialogueAnalysisRecord, ...],
        now: datetime,
    ) -> dto.DailySummary | dto.WeeklySummary:
        completed = {
            a.id: a for a in analyses if a.status == dto.StoredAnalysisStatus.COMPLETED
        }
        unreviewed = len(dialogues) - len(completed)
        coverage = dto.Coverage.PARTIAL if unreviewed else dto.Coverage.COMPLETE
        if record.manager_id is None:
            assert record.location_id is not None
            overview = self.reports.overview_for(
                account,
                snap,
                sessions,
                dto.Scope(kind=dto.ScopeKind.LOCATION, id=record.location_id),
                dto.Period(start=record.period_start, end=record.period_end),
                now,
            )
            return dto.WeeklySummary(
                id=record.id,
                location_id=record.location_id,
                period_start=record.period_start,
                period_end=record.period_end,
                completed_at=now,
                coverage=coverage,
                overview=overview,
                analysis_ids=[a.id for a in analyses],
            )
        groups: dict[tuple[str, str], set[str]] = defaultdict(set)
        labels: dict[tuple[str, str], str] = {}
        affected: set[str] = set()
        for finding in snap.analysis_findings.values():
            analysis = completed.get(finding.analysis_id)
            if analysis is None or finding.kind != dto.FindingKind.MANAGER_ERROR:
                continue
            assert finding.guideline_item is not None
            key = (analysis.guideline_snapshot.version, finding.guideline_item)
            label = next(
                c.title
                for c in analysis.guideline_snapshot.criteria
                if c.id == finding.guideline_item
            )
            if key in labels and labels[key] != label:
                raise ValueError("inconsistent criterion label")
            labels[key] = label
            groups[key].add(analysis.dialogue_id)
            affected.add(analysis.dialogue_id)
        evaluated: dict[tuple[str, str], int] = defaultdict(int)
        met: dict[tuple[str, str], int] = defaultdict(int)
        for analysis in completed.values():
            titles = {c.id: c.title for c in analysis.guideline_snapshot.criteria}
            for item in analysis.report.checklist_for_display:
                if item.status not in {"met", "partial", "missed"}:
                    continue
                key = (analysis.guideline_snapshot.version, item.id)
                labels[key] = titles[item.id]
                evaluated[key] += 1
                if item.status == "met":
                    met[key] += 1
        # Same 70% band as the quality view; never infer a strength from no finding.
        strong = sorted(
            (key for key in met if met[key] / evaluated[key] >= 0.7),
            key=lambda key: (-met[key] / evaluated[key], -evaluated[key], key),
        )[:3]
        weak = sorted(groups, key=lambda key: (-len(groups[key]), key))[:3]
        total = len(dialogues)
        summary_text = (
            f"За смену учтено диалогов: {total}. "
            f"Пригодных разборов: {len(completed)}. "
            f"Диалогов с недочётами по методичке: {len(affected)}."
        )
        if unreviewed:
            summary_text += (
                f" Без пригодного разбора: {unreviewed}. "
                "Выводы относятся только к разобранным разговорам."
            )
        strengths_text = (
            "Лучше всего получались следующие действия: "
            + "; ".join(
                f"«{labels[key]}» — выполнено в {met[key]} из {evaluated[key]} "
                "диалогов, где пункт удалось оценить"
                for key in strong
            )
            + ". Сохраняйте этот подход в следующих консультациях."
            if strong
            else "Пока недостаточно подтверждённых выполнений, "
            "чтобы выделить сильные стороны."
        )
        weaknesses_text = (
            "В следующей смене стоит уделить внимание следующим темам: "
            + "; ".join(
                f"«{labels[key]}» — недочёты в {len(groups[key])} "
                f"из {len(completed)} разобранных диалогов"
                for key in weak
            )
            + ". Подробности и обоснования — в связанных диалогах."
            if weak
            else (
                "В доступных разборах недочёты по методичке не зафиксированы. "
                "Это не означает, что все действия удалось оценить."
                if completed
                else "Пригодных разборов нет: слабые стороны оценить нельзя."
            )
        )
        return dto.DailySummary(
            id=record.id,
            manager_id=record.manager_id,
            work_date=work_date(record.period_start),
            period_start=record.period_start,
            period_end=record.period_end,
            completed_at=now,
            coverage=coverage,
            reviewed_dialogs=len(completed),
            unreviewed_dialogs=unreviewed,
            dialogues_with_findings=len(affected),
            summary_text=summary_text,
            strengths_text=strengths_text,
            weaknesses_text=weaknesses_text,
            missed_criteria=[
                dto.MissedCriterion(
                    id=key[1],
                    rubric_version=key[0],
                    label=labels[key],
                    count=len(ids),
                    dialogue_ids=sorted(ids, key=int),
                )
                for key, ids in sorted(groups.items())
            ],
        )
