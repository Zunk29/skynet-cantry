"""Authorized, snapshot-consistent adapters for the pure M05 calculations."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime, timedelta

from . import dto, metrics
from .catalog import AccessPolicy, Account, CatalogSnapshot, DemoCatalog
from .clock import Clock, aware_utc, work_date
from .domain import DialogueRecord, WorkSessionRecord
from .errors import AppError, forbidden, not_found
from .ports import CommercialSources, DialogueAttributes, Repository, RepositorySnapshot
from .reporting import build_loss_evidence, build_overview, moscow_period
from .work import session_dto

AttributesProvider = Callable[[], Mapping[str, DialogueAttributes]]
DialogueItem = Callable[[DialogueRecord, RepositorySnapshot], dto.DialogueListItem]
AnalysisState = Callable[[str], dto.AnalysisStatus]


class ReportsService:
    def __init__(
        self,
        repo: Repository,
        catalog: DemoCatalog,
        policy: AccessPolicy,
        clock: Clock,
        sources: CommercialSources | Callable[[], CommercialSources],
        extra_attributes: AttributesProvider | None = None,
        *,
        dialogue_item: DialogueItem | None = None,
        analysis_state: AnalysisState | None = None,
        confirmed_rubrics: frozenset[str] = frozenset({"consultation-4"}),
        criterion_mapping: tuple[metrics.CriterionMapping, ...] = (),
        source: str = "demo",
    ) -> None:
        self.repo, self.catalog, self.policy, self.clock = repo, catalog, policy, clock
        self.sources = sources
        self.extra_attributes = extra_attributes
        self.dialogue_item = dialogue_item
        self.analysis_state = analysis_state
        self.confirmed_rubrics = confirmed_rubrics
        self.criterion_mapping = criterion_mapping
        self.source = source

    def inputs_for(
        self,
        account: Account,
        snap: RepositorySnapshot,
        sessions: Sequence[WorkSessionRecord],
    ) -> metrics.ReportInputs:
        """Compile only authorized sources. Caller holds repo.lock for the snapshot."""
        for session in sessions:
            self.policy.session(account, session.id, snap)
        session_ids = {s.id for s in sessions}
        dialogues = {
            d.id: d for d in snap.dialogues.values() if d.work_session_id in session_ids
        }
        sources = self.sources() if callable(self.sources) else self.sources
        attributes = (
            {a.dialogue_id: a for a in sources.attributes.records}
            if sources.attributes.available
            else {}
        )
        if self.extra_attributes is not None:
            extra = dict(self.extra_attributes())
            if any(key != value.dialogue_id for key, value in extra.items()):
                raise ValueError("attribute key must equal dialogue ID")
            attributes.update(extra)
        analyses = {
            a.dialogue_id: a
            for a in snap.dialogue_analyses.values()
            if a.dialogue_id in dialogues
        }
        facts: list[metrics.DialogueFacts] = []
        quality: list[metrics.QualityObservation] = []
        for dialogue in dialogues.values():
            attr = attributes.get(dialogue.id)
            analysis = analyses.get(dialogue.id)
            completed = (
                analysis is not None
                and analysis.status == dto.StoredAnalysisStatus.COMPLETED
            )
            findings = tuple(
                dto.Finding(
                    kind=f.kind,
                    title=f.title,
                    description=f.description,
                    guideline_item=f.guideline_item,
                    recommendation=f.recommendation,
                    evidence_basis=f.evidence_basis,
                    verification_state=f.verification_state,
                    evidence=list(f.evidence_quotes),
                )
                for f in snap.analysis_findings.values()
                if completed and analysis is not None and f.analysis_id == analysis.id
            )
            facts.append(
                metrics.DialogueFacts(
                    id=dialogue.id,
                    occurred_at=aware_utc(dialogue.occurred_at),
                    client_type=attr.client_type if attr else dto.ClientType.UNKNOWN,
                    outcome=dialogue.outcome,
                    external_application_id=dialogue.external_application_id,
                    reason_code=attr.reason_code if attr else None,
                    topic_code=attr.topic_code if attr else None,
                    findings=findings,
                    replies=dialogue.replies,
                    analysis_completed=completed,
                    source_coverage=dto.SourceCoverage(analysis.report.source_coverage)
                    if analysis
                    else dto.SourceCoverage.UNKNOWN,
                )
            )
            if completed and analysis is not None:
                labels = {c.id: c.title for c in analysis.guideline_snapshot.criteria}
                replies = {r.id: r for r in dialogue.replies}
                quality.append(
                    metrics.QualityObservation(
                        dialogue_id=dialogue.id,
                        rubric_version=analysis.guideline_snapshot.version,
                        items=tuple(
                            dto.ChecklistItem(
                                id=i.id,
                                rubric_version=analysis.guideline_snapshot.version,
                                label=labels[i.id],
                                status=dto.ChecklistStatus(i.status),
                                evidence=[
                                    dto.Evidence(
                                        reply_id=ref,
                                        role=replies[ref].role,
                                        text=replies[ref].text,
                                    )
                                    for ref in i.evidence_ids
                                ],
                            )
                            for i in analysis.report.checklist_for_display
                        ),
                        snapshot_rules_confirmed=analysis.guideline_snapshot.version
                        in self.confirmed_rubrics,
                        checklist_completed_count=analysis.checklist_completed_count
                        or 0,
                    )
                )
        applications = tuple(
            metrics.ApplicationEvent(
                e.external_application_id,
                aware_utc(e.registered_at),
                e.origin_dialogue_id,
            )
            for e in sources.applications.records
            if e.origin_dialogue_id in dialogues
        )
        app_ids = {e.external_id for e in applications}
        # A source ID in the cohort can have an explicit origin outside it. Keep
        # that fact to reject a false local fallback, without exposing its visit.
        cohort_ids = {
            d.external_application_id
            for d in dialogues.values()
            if d.external_application_id
        }
        applications += tuple(
            metrics.ApplicationEvent(
                e.external_application_id,
                aware_utc(e.registered_at),
                e.origin_dialogue_id,
            )
            for e in sources.applications.records
            if e.origin_dialogue_id not in dialogues
            and e.external_application_id in cohort_ids
            and e.origin_dialogue_id in snap.dialogues
            and self.policy.permits_session(
                account,
                snap.work_sessions[
                    snap.dialogues[e.origin_dialogue_id].work_session_id
                ],
            )
        )
        app_ids.update(e.external_id for e in applications)
        for event in applications:
            self.policy.dialogue(account, event.origin_dialogue_id or "", snap)
        return metrics.ReportInputs(
            dialogues=tuple(facts),
            quality=tuple(quality),
            criterion_mapping=self.criterion_mapping,
            applications=applications,
            activations=tuple(
                metrics.ActivationEvent(
                    e.external_application_id,
                    aware_utc(e.activated_at),
                    f"{e.external_application_id}:{aware_utc(e.activated_at).isoformat()}",
                )
                for e in sources.activations.records
                if e.external_application_id in app_ids
            ),
            disconnections=tuple(
                metrics.DisconnectionEvent(
                    e.subscriber_id,
                    e.origin_dialogue_id,
                    aware_utc(e.disconnected_at),
                    f"{e.subscriber_id}:{aware_utc(e.disconnected_at).isoformat()}:{e.origin_dialogue_id}",
                    e.reason_code,
                )
                for e in sources.disconnections.records
                if e.origin_dialogue_id in dialogues
            ),
            application_source=metrics.SourceState(sources.applications.coverage),
            activation_source=metrics.SourceState(sources.activations.coverage),
            disconnection_source=metrics.SourceState(sources.disconnections.coverage),
            dialogue_source=metrics.SourceState(
                dto.Coverage.PARTIAL
                if sources.attributes.partial
                else dto.Coverage.COMPLETE,
                "attributes_partial" if sources.attributes.partial else None,
            ),
        )

    def overview_for(
        self,
        account: Account,
        snap: RepositorySnapshot,
        sessions: Sequence[WorkSessionRecord],
        scope: dto.Scope,
        period: dto.Period,
        as_of: datetime,
    ) -> dto.Overview:
        """Trusted summary adapter: supplied detached snapshot, all sessions rechecked."""
        return build_overview(
            scope, period, as_of, self.inputs_for(account, snap, sessions)
        ).model_copy(update={"source": self.source})

    def _period(
        self, query: dto.DateRangeQuery, sessions: Sequence[WorkSessionRecord]
    ) -> dto.Period:
        if query.from_date is not None:
            return moscow_period(query.from_date, query.to_date)
        dates = [work_date(s.started_at) for s in sessions]
        return (
            moscow_period(min(dates), max(dates))
            if dates
            else moscow_period(work_date(self.clock.now()))
        )

    def _location(
        self,
        account: Account,
        location_id: str,
        query: dto.DateRangeQuery,
        snap: RepositorySnapshot,
    ) -> tuple[tuple[WorkSessionRecord, ...], dto.Scope, dto.Period]:
        self.policy.require_supervisor(account)
        allowed = self.policy.allowed_sessions(account, snap)
        if location_id not in snap.locations or not (
            self.policy.permits_location(account, location_id)
            or any(s.location_id == location_id for s in allowed)
        ):
            raise not_found()
        catalog = self.catalog.snapshot()
        dispatch_id = query.dispatch_id
        if dispatch_id is None and query.from_date is None and catalog.available:
            candidates = []
            for dispatch in catalog.dispatches.values():
                if dispatch.location_id != location_id:
                    continue
                try:
                    self.policy.dispatch_sessions(account, dispatch.id, snap)
                except AppError as error:
                    if error.status == 404:
                        continue
                    raise
                candidates.append(dispatch)
            if candidates:
                dispatch_id = max(candidates, key=lambda d: (d.work_date, d.id)).id
        if dispatch_id is not None:
            if not catalog.available:
                raise AppError(
                    503, dto.ErrorCode.SOURCE_UNAVAILABLE, "Расписание недоступно"
                )
            selected_dispatch = catalog.dispatches.get(dispatch_id)
            if (
                selected_dispatch is None
                or selected_dispatch.location_id != location_id
            ):
                raise not_found()
            sessions = self.policy.dispatch_sessions(account, dispatch_id, snap)
            period = moscow_period(selected_dispatch.work_date)
        else:
            sessions = tuple(s for s in allowed if s.location_id == location_id)
            period = self._period(query, sessions)
        return (
            sessions,
            dto.Scope(
                kind=dto.ScopeKind.LOCATION, id=location_id, dispatch_id=dispatch_id
            ),
            period,
        )

    def location_overview(
        self, account: Account, location_id: str, query: dto.DateRangeQuery
    ) -> dto.Overview:
        with self.repo.lock:
            snap = self.repo.snapshot()
            sessions, scope, period = self._location(account, location_id, query, snap)
            return self.overview_for(
                account,
                snap,
                sessions,
                scope,
                period,
                query.as_of or aware_utc(self.clock.now()),
            )

    def _team(
        self,
        account: Account,
        team_id: str,
        query: dto.DateRangeQuery,
        snap: RepositorySnapshot,
    ) -> tuple[tuple[WorkSessionRecord, ...], dto.Scope, dto.Period]:
        if query.dispatch_id is not None:
            catalog = self.catalog.snapshot()
            dispatch = catalog.dispatches.get(query.dispatch_id)
            if dispatch is None or dispatch.team_id != team_id:
                raise not_found()
            sessions = self.policy.dispatch_sessions(account, dispatch.id, snap)
            return (
                sessions,
                dto.Scope(kind=dto.ScopeKind.TEAM, id=team_id, dispatch_id=dispatch.id),
                moscow_period(dispatch.work_date),
            )
        sessions = self.policy.team_sessions(
            account,
            team_id,
            from_date=query.from_date,
            to_date=query.to_date,
            snapshot=snap,
        )
        return (
            sessions,
            dto.Scope(kind=dto.ScopeKind.TEAM, id=team_id),
            self._period(query, sessions),
        )

    def team_overview(
        self, account: Account, team_id: str, query: dto.DateRangeQuery
    ) -> dto.TeamOverview:
        self.policy.require_supervisor(account)
        with self.repo.lock:
            snap = self.repo.snapshot()
            self.policy.check_account(account, snap)
            catalog = self.catalog.snapshot()
            as_of = query.as_of or aware_utc(self.clock.now())
            if not catalog.available:
                unavailable = metrics.SourceState(
                    dto.Coverage.UNAVAILABLE, "schedule_unavailable"
                )
                overview = build_overview(
                    dto.Scope(kind=dto.ScopeKind.TEAM, id=team_id),
                    self._period(query, ()),
                    as_of,
                    metrics.ReportInputs(
                        dialogue_source=unavailable,
                        application_source=unavailable,
                        activation_source=unavailable,
                        disconnection_source=unavailable,
                    ),
                )
                return dto.TeamOverview(
                    **overview.model_dump(),
                    team=None,
                    members=[],
                    dispatches=[],
                    member_overviews=[],
                    catalog_coverage=dto.Coverage.UNAVAILABLE,
                    catalog_reason_code="schedule_unavailable",
                )
            sessions, scope, period = self._team(account, team_id, query, snap)
            overview = self.overview_for(account, snap, sessions, scope, period, as_of)
            dispatches = []
            manager_ids = {
                s.manager_id
                for s in sessions
                if period.start <= s.started_at < period.end
            }
            for dispatch in catalog.dispatches.values():
                if (
                    dispatch.team_id != team_id
                    or not period.start
                    <= moscow_period(dispatch.work_date).start
                    < period.end
                ):
                    continue
                if scope.dispatch_id is not None and scope.dispatch_id != dispatch.id:
                    continue
                try:
                    linked = self.policy.dispatch_sessions(account, dispatch.id, snap)
                except AppError as error:
                    if error.status == 404:
                        continue
                    raise
                dispatches.append(dto.Dispatch(**dispatch.model_dump()))
                manager_ids.update(s.manager_id for s in linked)
                if self.policy.permits_location(account, dispatch.location_id):
                    manager_ids.update(
                        a.manager_id
                        for a in catalog.assignments.values()
                        if a.dispatch_id == dispatch.id
                    )
            managers = [
                dto.Manager(
                    **snap.managers[key].model_dump(include={"id", "name", "is_active"})
                )
                for key in sorted(manager_ids, key=int)
            ]
            return dto.TeamOverview(
                **overview.model_dump(),
                team=dto.Team(
                    **catalog.teams[team_id].model_dump(),
                    members=[
                        dto.TeamMember(
                            manager=manager,
                            valid_from=membership.valid_from,
                            valid_to=membership.valid_to,
                        )
                        for manager in managers
                        for membership in catalog.memberships
                        if membership.team_id == team_id
                        and membership.manager_id == manager.id
                        and moscow_period(membership.valid_from).start < period.end
                        and (
                            membership.valid_to is None
                            or moscow_period(membership.valid_to).end > period.start
                        )
                    ],
                ),
                members=managers,
                dispatches=sorted(dispatches, key=lambda d: (d.work_date, d.id)),
                member_overviews=[
                    self.overview_for(
                        account,
                        snap,
                        tuple(s for s in sessions if s.manager_id == manager.id),
                        dto.Scope(kind=dto.ScopeKind.MANAGER, id=manager.id),
                        period,
                        as_of,
                    )
                    for manager in managers
                ],
                catalog_coverage=dto.Coverage.COMPLETE,
                catalog_reason_code=None,
            )

    def loss_evidence(
        self,
        account: Account,
        scope_kind: dto.ScopeKind,
        scope_id: str,
        query: dto.DateRangeQuery,
        reason_code: str | None = None,
        loss_kind: dto.LossKind | None = None,
    ) -> dto.LossEvidenceList:
        self.policy.require_supervisor(account)
        with self.repo.lock:
            snap = self.repo.snapshot()
            if scope_kind == dto.ScopeKind.LOCATION:
                sessions, _, period = self._location(account, scope_id, query, snap)
            elif scope_kind == dto.ScopeKind.TEAM:
                if not self.catalog.snapshot().available:
                    self.policy.check_account(account, snap)
                    return dto.LossEvidenceList(
                        items=[],
                        next_cursor=None,
                        coverage=dto.Coverage.UNAVAILABLE,
                        reason_code="schedule_unavailable",
                    )
                sessions, _, period = self._team(account, scope_id, query, snap)
            else:
                raise AppError(
                    400, dto.ErrorCode.INVALID_FILTER, "Некорректная область"
                )
            return build_loss_evidence(
                period,
                query.as_of or aware_utc(self.clock.now()),
                self.inputs_for(account, snap, sessions),
                reason_code=reason_code,
                kind=loss_kind,
            )

    def published_daily(
        self,
        account: Account,
        snap: RepositorySnapshot,
        manager_id: str,
        through: date,
    ) -> tuple[dto.DailySummary | None, dto.SummaryAvailability]:
        candidates = [
            s
            for s in snap.summaries.values()
            if s.manager_id == manager_id
            and s.status == dto.SummaryStatus.COMPLETED
            and work_date(s.period_start) <= through
            and s.completed_at is not None
            and s.completed_at <= self.clock.now()
        ]
        if not candidates:
            return None, dto.SummaryAvailability.NOT_PUBLISHED
        latest = max(candidates, key=lambda s: (s.period_start, int(s.id)))
        try:
            self.policy.summary(account, latest.id, snap)
        except AppError as error:
            if error.status == 404:
                return None, dto.SummaryAvailability.UNAVAILABLE
            raise
        assert isinstance(latest.content, dto.DailySummary)
        return latest.content.model_copy(deep=True), dto.SummaryAvailability.AVAILABLE

    def _session_items(
        self,
        sessions: Sequence[WorkSessionRecord],
        snap: RepositorySnapshot,
        catalog: CatalogSnapshot,
    ) -> list[dto.WorkSessionListItem]:
        assignments = (
            {sid: a for a in catalog.assignments.values() for sid in a.work_session_ids}
            if catalog.available
            else {}
        )
        result = []
        for s in sorted(
            sessions, key=lambda s: (s.started_at, int(s.id)), reverse=True
        ):
            assignment = assignments.get(s.id)
            dispatch = (
                catalog.dispatches[assignment.dispatch_id] if assignment else None
            )
            result.append(
                dto.WorkSessionListItem(
                    **session_dto(
                        s, snap.locations[s.location_id].settlement
                    ).model_dump(),
                    manager_id=s.manager_id,
                    manager_name=snap.managers[s.manager_id].name,
                    assignment_id=assignment.id if assignment else None,
                    dispatch_id=dispatch.id if dispatch else None,
                    team_id=dispatch.team_id if dispatch else None,
                )
            )
        return result

    def manager_profile(
        self, account: Account, manager_id: str, query: dto.DateRangeQuery
    ) -> dto.ManagerProfile:
        self.policy.require_supervisor(account)
        with self.repo.lock:
            snap = self.repo.snapshot()
            allowed = self.policy.allowed_sessions(account, snap)
            owned = tuple(s for s in allowed if s.manager_id == manager_id)
            if manager_id not in snap.managers or (
                not owned and not account.global_supervisor
            ):
                raise not_found()
            if query.dispatch_id is not None:
                linked = self.policy.dispatch_sessions(account, query.dispatch_id, snap)
                owned = tuple(s for s in linked if s.manager_id == manager_id)
                period = moscow_period(
                    self.catalog.snapshot().dispatches[query.dispatch_id].work_date
                )
            else:
                period = self._period(query, owned)
            sessions = tuple(
                s for s in owned if period.start <= s.started_at < period.end
            )
            overview = self.overview_for(
                account,
                snap,
                sessions,
                dto.Scope(kind=dto.ScopeKind.MANAGER, id=manager_id),
                period,
                query.as_of or aware_utc(self.clock.now()),
            )
            published, availability = self.published_daily(
                account,
                snap,
                manager_id,
                work_date(period.end - timedelta(microseconds=1)),
            )
            manager = snap.managers[manager_id]
            return dto.ManagerProfile(
                manager=dto.Manager(
                    id=manager.id, name=manager.name, is_active=manager.is_active
                ),
                overview=overview,
                location_count=len({s.location_id for s in sessions}),
                session_count=len(sessions),
                work_sessions=self._session_items(
                    sessions, snap, self.catalog.snapshot()
                ),
                latest_daily_summary=published,
                summary_availability=availability,
                summary_coverage=published.coverage
                if published
                else dto.Coverage.UNAVAILABLE,
                summary_reason_code=None
                if published
                else f"summary_{availability.value}",
            )

    def item(
        self, record: DialogueRecord, snap: RepositorySnapshot
    ) -> dto.DialogueListItem:
        """Metadata projection only; authorization is performed by the caller."""
        if self.dialogue_item is not None:
            return self.dialogue_item(record, snap)
        analysis = next(
            (a for a in snap.dialogue_analyses.values() if a.dialogue_id == record.id),
            None,
        )
        state = (
            dto.AnalysisStatus(analysis.status.value)
            if analysis
            else (
                self.analysis_state(record.id)
                if self.analysis_state
                else dto.AnalysisStatus.NOT_ANALYZED
            )
        )
        sources = self.sources() if callable(self.sources) else self.sources
        attrs = (
            {a.dialogue_id: a for a in sources.attributes.records}
            if sources.attributes.available
            else {}
        )
        if self.extra_attributes is not None:
            attrs.update(self.extra_attributes())
        attr = attrs.get(record.id)
        return dto.DialogueListItem(
            id=record.id,
            work_session_id=record.work_session_id,
            occurred_at=record.occurred_at,
            client_type=attr.client_type if attr else dto.ClientType.UNKNOWN,
            category=record.category,
            outcome=record.outcome,
            analysis_status=state,
        )

    def work_context(self, account: Account) -> dto.WorkContext:
        with self.repo.lock:
            snap = self.repo.snapshot()
            self.policy.check_account(account, snap)
            if account.role != dto.Role.MANAGER or account.manager_id is None:
                raise forbidden()
            sessions = self.policy.allowed_sessions(account, snap)
            if not sessions:
                return dto.WorkContext(
                    work_session=None,
                    work_date=None,
                    latest_dialogue=None,
                    quality=None,
                    current_daily_summary_status=None,
                    last_published_daily_summary=None,
                )
            opened = [s for s in sessions if s.ended_at is None]
            if len(opened) > 1:
                logging.getLogger(__name__).warning(
                    "parallel_open_sessions count=%s", len(opened)
                )
            selected = max(opened or sessions, key=lambda s: (s.started_at, int(s.id)))
            day = work_date(selected.started_at)
            dialogues = [
                d for d in snap.dialogues.values() if d.work_session_id == selected.id
            ]
            latest = (
                max(dialogues, key=lambda d: (d.occurred_at, int(d.id)))
                if dialogues
                else None
            )
            if latest is not None:
                self.policy.dialogue(account, latest.id, snap)
            quality = self.overview_for(
                account,
                snap,
                (selected,),
                dto.Scope(kind=dto.ScopeKind.MANAGER, id=account.manager_id),
                moscow_period(day),
                aware_utc(self.clock.now()),
            ).quality
            daily = next(
                (
                    s
                    for s in snap.summaries.values()
                    if s.manager_id == account.manager_id
                    and work_date(s.period_start) == day
                ),
                None,
            )
            if daily is not None:
                self.policy.summary(account, daily.id, snap)
            published, availability = self.published_daily(
                account, snap, account.manager_id, day
            )
            return dto.WorkContext(
                work_session=session_dto(
                    selected, snap.locations[selected.location_id].settlement
                ),
                work_date=day,
                latest_dialogue=self.item(latest, snap) if latest else None,
                quality=quality if quality.rubric_versions else None,
                current_daily_summary_status=daily.status if daily else None,
                last_published_daily_summary=published,
                last_published_daily_summary_availability=availability,
            )
