"""Versioned schedule, server-owned demo identities and session-scoped access."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from datetime import date
from secrets import token_urlsafe
from types import MappingProxyType

from pydantic import model_validator

from . import dto
from .clock import work_date
from .domain import (
    DialogueRecord,
    Record,
    SummaryRecord,
    WorkSessionRecord,
)
from .errors import AppError, forbidden, not_found
from .ports import Repository, RepositorySnapshot

SESSION_COOKIE = "signal_session"


class Account(Record):
    id: dto.Text
    name: dto.Text
    role: dto.Role
    manager_id: dto.BigIntId | None = None
    # None = all locations; session grants are additive, never URL-derived.
    allowed_location_ids: tuple[dto.BigIntId, ...] | None = ()
    allowed_session_ids: tuple[dto.BigIntId, ...] = ()

    @model_validator(mode="after")
    def identity(self):
        if (self.role == dto.Role.MANAGER) != (self.manager_id is not None):
            raise ValueError("Account role and manager must agree")
        return self

    @property
    def global_supervisor(self) -> bool:
        return self.role == dto.Role.SUPERVISOR and self.allowed_location_ids is None


class Membership(Record):
    team_id: dto.Text
    manager_id: dto.BigIntId
    valid_from: date
    valid_to: date | None = None

    @model_validator(mode="after")
    def interval(self):
        if self.valid_to is not None and self.valid_to < self.valid_from:
            raise ValueError("Invalid membership interval")
        return self

    def includes(self, value: date) -> bool:
        return self.valid_from <= value and (
            self.valid_to is None or value <= self.valid_to
        )


class TeamRecord(Record):
    id: dto.Text
    name: dto.Text


class DispatchRecord(Record):
    id: dto.Text
    team_id: dto.Text
    location_id: dto.BigIntId
    mobile_office_id: dto.Text
    work_date: date


class AssignmentRecord(Record):
    id: dto.Text
    dispatch_id: dto.Text
    manager_id: dto.BigIntId
    work_session_ids: tuple[dto.BigIntId, ...] = ()


@dataclass(frozen=True)
class CatalogSnapshot:
    version: str
    available: bool
    teams: Mapping[str, TeamRecord]
    memberships: tuple[Membership, ...]
    dispatches: Mapping[str, DispatchRecord]
    assignments: Mapping[str, AssignmentRecord]
    mobile_offices: Mapping[str, str]


class DemoCatalog:
    def __init__(
        self,
        repository: Repository,
        *,
        teams: Sequence[TeamRecord],
        memberships: Sequence[Membership],
        dispatches: Sequence[DispatchRecord],
        assignments: Sequence[AssignmentRecord],
        mobile_offices: Mapping[str, str],
        version: str = "demo-schedule-1",
        available: bool = True,
    ):
        self.repository = repository
        self._version = version
        self._available = available
        self._teams = self._index(teams)
        self._memberships = tuple(deepcopy(memberships))
        self._dispatches = self._index(dispatches)
        self._assignments = self._index(assignments)
        self._offices = dict(mobile_offices)
        self.validate(repository.snapshot())

    @staticmethod
    def _index(records):
        result = {r.id: type(r)(**deepcopy(r.__dict__)) for r in records}
        if len(result) != len(records):
            raise ValueError("Duplicate catalog ID")
        return result

    def snapshot(self) -> CatalogSnapshot:
        with self.repository.lock:
            return CatalogSnapshot(
                self._version,
                self._available,
                MappingProxyType(deepcopy(self._teams)),
                deepcopy(self._memberships),
                MappingProxyType(deepcopy(self._dispatches)),
                MappingProxyType(deepcopy(self._assignments)),
                MappingProxyType(deepcopy(self._offices)),
            )

    def set_available(self, available: bool) -> None:
        with self.repository.lock:
            self._available = available

    @contextmanager
    def atomic(self) -> Iterator[None]:
        """Compose schedule and repository writes under the same reentrant lock."""
        with self.repository.lock:
            before = deepcopy((self._assignments, self._dispatches))
            try:
                yield
            except BaseException:
                self._assignments, self._dispatches = before
                raise

    def validate(
        self, snapshot: RepositorySnapshot, *, demo_shape: bool = False
    ) -> None:
        catalog = self.snapshot()
        if not catalog.version.strip():
            raise ValueError("Catalog version required")
        for member in catalog.memberships:
            if (
                member.team_id not in catalog.teams
                or member.manager_id not in snapshot.managers
            ):
                raise ValueError("Unknown membership reference")
        for index, member in enumerate(catalog.memberships):
            for other in catalog.memberships[index + 1 :]:
                if member.manager_id != other.manager_id:
                    continue
                if member.valid_from <= (
                    other.valid_to or date.max
                ) and other.valid_from <= (member.valid_to or date.max):
                    raise ValueError("Overlapping manager membership")
        session_dispatch: dict[str, str] = {}
        for dispatch in catalog.dispatches.values():
            if (
                dispatch.team_id not in catalog.teams
                or dispatch.location_id not in snapshot.locations
                or dispatch.mobile_office_id not in catalog.mobile_offices
            ):
                raise ValueError("Unknown dispatch reference")
            assignments = [
                a for a in catalog.assignments.values() if a.dispatch_id == dispatch.id
            ]
            if len(assignments) != 2 or len({a.manager_id for a in assignments}) != 2:
                raise ValueError("Dispatch requires two distinct assigned managers")
            for assignment in assignments:
                if not any(
                    m.manager_id == assignment.manager_id
                    and m.team_id == dispatch.team_id
                    and m.includes(dispatch.work_date)
                    for m in catalog.memberships
                ):
                    raise ValueError("Manager is not a historical team member")
                if len(set(assignment.work_session_ids)) != len(
                    assignment.work_session_ids
                ):
                    raise ValueError("Duplicate assigned session")
                for session_id in assignment.work_session_ids:
                    session = snapshot.work_sessions.get(session_id)
                    if (
                        session is None
                        or session.manager_id != assignment.manager_id
                        or session.location_id != dispatch.location_id
                        or session.mobile_office_id != dispatch.mobile_office_id
                        or work_date(session.started_at) != dispatch.work_date
                        or (
                            session.ended_at is not None
                            and work_date(session.ended_at) != dispatch.work_date
                        )
                        or session_id in session_dispatch
                    ):
                        raise ValueError("Invalid explicit session assignment")
                    session_dispatch[session_id] = dispatch.id
        if any(
            a.dispatch_id not in catalog.dispatches
            for a in catalog.assignments.values()
        ):
            raise ValueError("Unknown assignment dispatch")
        if demo_shape:
            if len(catalog.teams) != 6:
                raise ValueError("Demo requires six teams")
            for team in catalog.teams.values():
                if len([m for m in catalog.memberships if m.team_id == team.id]) != 4:
                    raise ValueError("Demo requires four members per team")

    def replace_schedule(
        self,
        assignments: Sequence[AssignmentRecord],
        dispatches: Sequence[DispatchRecord] = (),
    ) -> None:
        """Internal atomic batch writer; public authorization lives in CatalogService."""
        with self.atomic():
            incoming = self._index(assignments)
            incoming_dispatches = self._index(dispatches)
            self._assignments.update(incoming)
            self._dispatches.update(incoming_dispatches)
            self.validate(self.repository.snapshot())


class AccessPolicy:
    def __init__(self, repository: Repository, catalog: DemoCatalog):
        self.repository = repository
        self.catalog = catalog

    def check_account(
        self, account: Account, snapshot: RepositorySnapshot | None = None
    ) -> None:
        if account.role == dto.Role.MANAGER:
            snap = snapshot or self.repository.snapshot()
            manager = snap.managers.get(account.manager_id or "")
            if manager is None or not manager.is_active:
                raise forbidden()

    def require_supervisor(self, account: Account) -> None:
        self.check_account(account)
        if account.role != dto.Role.SUPERVISOR:
            raise forbidden()

    def permits_session(self, account: Account, session: WorkSessionRecord) -> bool:
        if account.role == dto.Role.MANAGER:
            return account.manager_id == session.manager_id
        return (
            account.allowed_location_ids is None
            or session.location_id in account.allowed_location_ids
            or session.id in account.allowed_session_ids
        )

    def permits_location(self, account: Account, location_id: str) -> bool:
        return account.role == dto.Role.SUPERVISOR and (
            account.allowed_location_ids is None
            or location_id in account.allowed_location_ids
        )

    def session(
        self,
        account: Account,
        session_id: str,
        snapshot: RepositorySnapshot | None = None,
    ) -> WorkSessionRecord:
        snap = snapshot or self.repository.snapshot()
        self.check_account(account, snap)
        session = snap.work_sessions.get(session_id)
        if session is None or not self.permits_session(account, session):
            raise not_found()
        return session

    def dialogue(
        self,
        account: Account,
        dialogue_id: str,
        snapshot: RepositorySnapshot | None = None,
    ) -> DialogueRecord:
        snap = snapshot or self.repository.snapshot()
        self.check_account(account, snap)
        dialogue = snap.dialogues.get(dialogue_id)
        if dialogue is None:
            raise not_found()
        self.session(account, dialogue.work_session_id, snap)
        return dialogue

    def allowed_sessions(
        self, account: Account, snapshot: RepositorySnapshot | None = None
    ) -> tuple[WorkSessionRecord, ...]:
        snap = snapshot or self.repository.snapshot()
        self.check_account(account, snap)
        return tuple(
            s for s in snap.work_sessions.values() if self.permits_session(account, s)
        )

    def summary(
        self,
        account: Account,
        summary_id: str,
        snapshot: RepositorySnapshot | None = None,
    ) -> SummaryRecord:
        snap = snapshot or self.repository.snapshot()
        self.check_account(account, snap)
        summary = snap.summaries.get(summary_id)
        if summary is None:
            raise not_found()
        if account.role == dto.Role.MANAGER:
            if summary.manager_id != account.manager_id:
                raise not_found()
        elif summary.location_id is not None:
            if not self.permits_location(account, summary.location_id):
                raise not_found()
        # Even a summary owned by an allowed manager may contain a forbidden point.
        for source in snap.summary_sources.values():
            if source.summary_id == summary_id:
                analysis = snap.dialogue_analyses[source.analysis_id]
                self.dialogue(account, analysis.dialogue_id, snap)
        # Pending / empty summaries must not reveal an unrelated manager's metadata.
        if summary.manager_id is not None and account.role == dto.Role.SUPERVISOR:
            relevant = [
                s
                for s in snap.work_sessions.values()
                if s.manager_id == summary.manager_id
                and summary.period_start <= s.started_at < summary.period_end
            ]
            if not relevant or any(
                not self.permits_session(account, s) for s in relevant
            ):
                raise not_found()
        return summary

    def dispatch_sessions(
        self,
        account: Account,
        dispatch_id: str,
        snapshot: RepositorySnapshot | None = None,
    ) -> tuple[WorkSessionRecord, ...]:
        self.require_supervisor(account)
        catalog = self.catalog.snapshot()
        if not catalog.available:
            raise AppError(
                503, dto.ErrorCode.SOURCE_UNAVAILABLE, "Расписание недоступно"
            )
        dispatch = catalog.dispatches.get(dispatch_id)
        if dispatch is None:
            raise not_found()
        snap = snapshot or self.repository.snapshot()
        ids = [
            session_id
            for a in catalog.assignments.values()
            if a.dispatch_id == dispatch.id
            for session_id in a.work_session_ids
        ]
        sessions = tuple(
            snap.work_sessions[key]
            for key in ids
            if key in snap.work_sessions
            and self.permits_session(account, snap.work_sessions[key])
        )
        if not sessions and not self.permits_location(account, dispatch.location_id):
            raise not_found()
        return sessions

    def team_sessions(
        self,
        account: Account,
        team_id: str,
        *,
        from_date: date | None = None,
        to_date: date | None = None,
        snapshot: RepositorySnapshot | None = None,
    ) -> tuple[WorkSessionRecord, ...]:
        self.require_supervisor(account)
        catalog = self.catalog.snapshot()
        if not catalog.available:
            raise AppError(
                503, dto.ErrorCode.SOURCE_UNAVAILABLE, "Расписание недоступно"
            )
        if team_id not in catalog.teams:
            raise not_found()
        if (from_date is None) != (to_date is None) or (
            from_date is not None and to_date is not None and to_date < from_date
        ):
            raise AppError(400, dto.ErrorCode.INVALID_FILTER, "Некорректный период")
        snap = snapshot or self.repository.snapshot()
        result: dict[str, WorkSessionRecord] = {}
        visible = False
        for dispatch in catalog.dispatches.values():
            if dispatch.team_id != team_id:
                continue
            if from_date is not None and to_date is not None:
                if not from_date <= dispatch.work_date <= to_date:
                    continue
            ids = [
                sid
                for a in catalog.assignments.values()
                if a.dispatch_id == dispatch.id
                for sid in a.work_session_ids
            ]
            # No fallback on manager/date/office: explicit session IDs only.
            for key in ids:
                session = snap.work_sessions.get(key)
                if session is not None and self.permits_session(account, session):
                    result[key] = session
                    visible = True
            visible |= self.permits_location(account, dispatch.location_id)
        if not visible:
            raise not_found()
        return tuple(result.values())


class DemoSessionService:
    """Token is returned only to the HTTP cookie adapter, never inside public DTOs."""

    def __init__(self, repository: Repository, accounts: Sequence[Account]):
        self.repository = repository
        self._accounts = {a.id: deepcopy(a) for a in accounts}
        if len(self._accounts) != len(accounts):
            raise ValueError("Duplicate account")
        self._sessions: dict[str, str] = {}

    def accounts(self) -> dto.DemoAccountList:
        return dto.DemoAccountList(
            items=[
                dto.DemoAccount(
                    id=a.id, name=a.name, role=a.role, manager_id=a.manager_id
                )
                for a in self._accounts.values()
            ],
            next_cursor=None,
        )

    def create(
        self, account_id: str, password: str | None = None
    ) -> tuple[str, dto.Me]:
        with self.repository.lock:
            account = self._accounts.get(account_id)
            if account is None:
                raise not_found()
            self._check_active(account)
            token = token_urlsafe(32)
            self._sessions[token] = account.id
            return token, self._me(account)

    def _check_active(self, account: Account) -> None:
        if account.manager_id is not None:
            manager = self.repository.snapshot().managers.get(account.manager_id)
            if manager is None or not manager.is_active:
                raise forbidden()

    def resolve(self, token: str | None) -> Account:
        with self.repository.lock:
            account_id = self._sessions.get(token or "")
            if account_id is None:
                raise AppError(401, dto.ErrorCode.UNAUTHENTICATED, "Требуется вход")
            account = self._accounts[account_id]
            self._check_active(account)
            return deepcopy(account)

    def me(self, token: str | None) -> dto.Me:
        return self._me(self.resolve(token))

    @staticmethod
    def _me(account: Account) -> dto.Me:
        return dto.Me(
            account_id=account.id,
            name=account.name,
            role=account.role,
            manager_id=account.manager_id,
        )

    def revoke(self, token: str) -> None:
        with self.repository.lock:
            self._sessions.pop(token, None)


class CatalogService:
    def __init__(
        self, repository: Repository, catalog: DemoCatalog, policy: AccessPolicy
    ):
        self.repository = repository
        self.catalog = catalog
        self.policy = policy

    def locations(self, account: Account) -> dto.LocationList:
        self.policy.require_supervisor(account)
        with self.repository.lock:
            snapshot = self.repository.snapshot()
            granted = {
                s.location_id for s in self.policy.allowed_sessions(account, snapshot)
            }
            return dto.LocationList(
                items=[
                    dto.Location(
                        id=location.id,
                        name=location.settlement,
                        district=location.district,
                    )
                    for location in snapshot.locations.values()
                    if self.policy.permits_location(account, location.id)
                    or location.id in granted
                ],
                next_cursor=None,
            )

    def managers(self, account: Account) -> dto.ManagerList:
        self.policy.require_supervisor(account)
        with self.repository.lock:
            snapshot = self.repository.snapshot()
            visible = {
                s.manager_id for s in self.policy.allowed_sessions(account, snapshot)
            }
            catalog = self.catalog.snapshot()
            if catalog.available:
                visible.update(
                    a.manager_id
                    for a in catalog.assignments.values()
                    if self.policy.permits_location(
                        account, catalog.dispatches[a.dispatch_id].location_id
                    )
                )
            return dto.ManagerList(
                items=[
                    dto.Manager(id=m.id, name=m.name, is_active=m.is_active)
                    for m in snapshot.managers.values()
                    if account.global_supervisor or m.id in visible
                ],
                next_cursor=None,
            )

    def mobile_offices(self, account: Account) -> dto.MobileOfficeList:
        self.policy.require_supervisor(account)
        with self.repository.lock:
            catalog = self.catalog.snapshot()
            visible = {
                s.mobile_office_id for s in self.policy.allowed_sessions(account)
            }
            if catalog.available:
                visible.update(
                    d.mobile_office_id
                    for d in catalog.dispatches.values()
                    if self.policy.permits_location(account, d.location_id)
                )
            return dto.MobileOfficeList(
                items=[
                    dto.MobileOffice(id=key, name=name)
                    for key, name in catalog.mobile_offices.items()
                    if key in visible
                ],
                next_cursor=None,
            )

    def dispatches(self, account: Account, location_id: str) -> dto.DispatchList:
        self.policy.require_supervisor(account)
        if location_id not in {item.id for item in self.locations(account).items}:
            raise not_found()
        with self.repository.lock:
            catalog = self.catalog.snapshot()
            if not catalog.available:
                return dto.DispatchList(
                    items=[],
                    next_cursor=None,
                    coverage=dto.Coverage.UNAVAILABLE,
                    reason_code="schedule_unavailable",
                )
            items = []
            for dispatch in catalog.dispatches.values():
                if dispatch.location_id != location_id:
                    continue
                try:
                    self.policy.dispatch_sessions(account, dispatch.id)
                except AppError as error:
                    if error.status == 404:
                        continue
                    raise
                items.append(dto.Dispatch(**dispatch.model_dump()))
            return dto.DispatchList(items=items, next_cursor=None)

    def assignments(self, account: Account) -> dto.AssignmentList:
        self.policy.require_supervisor(account)
        with self.repository.lock:
            catalog = self.catalog.snapshot()
            if not catalog.available:
                return dto.AssignmentList(
                    items=[],
                    next_cursor=None,
                    coverage=dto.Coverage.UNAVAILABLE,
                    reason_code="schedule_unavailable",
                )
            snapshot = self.repository.snapshot()
            items = []
            for assignment in catalog.assignments.values():
                dispatch = catalog.dispatches[assignment.dispatch_id]
                ids = [
                    sid
                    for sid in assignment.work_session_ids
                    if self.policy.permits_session(account, snapshot.work_sessions[sid])
                ]
                if (
                    not self.policy.permits_location(account, dispatch.location_id)
                    and not ids
                ):
                    continue
                items.append(
                    dto.Assignment(
                        id=assignment.id,
                        dispatch_id=assignment.dispatch_id,
                        manager_id=assignment.manager_id,
                        work_session_ids=ids,
                    )
                )
            return dto.AssignmentList(items=items, next_cursor=None)

    def teams(self, account: Account) -> dto.TeamList:
        self.policy.require_supervisor(account)
        catalog = self.catalog.snapshot()
        if not catalog.available:
            return dto.TeamList(
                items=[],
                next_cursor=None,
                coverage=dto.Coverage.UNAVAILABLE,
                reason_code="schedule_unavailable",
            )
        snap = self.repository.snapshot()
        teams = []
        for team in catalog.teams.values():
            try:
                self.policy.team_sessions(account, team.id, snapshot=snap)
            except AppError as error:
                if error.status == 404:
                    continue
                raise
            members = []
            visible_assignments = [
                a
                for a in catalog.assignments.values()
                if self.policy.permits_location(
                    account, catalog.dispatches[a.dispatch_id].location_id
                )
                or any(
                    sid in snap.work_sessions
                    and self.policy.permits_session(account, snap.work_sessions[sid])
                    for sid in a.work_session_ids
                )
            ]
            for membership in catalog.memberships:
                if membership.team_id != team.id:
                    continue
                if not any(
                    a.manager_id == membership.manager_id
                    and catalog.dispatches[a.dispatch_id].team_id == team.id
                    and membership.includes(catalog.dispatches[a.dispatch_id].work_date)
                    for a in visible_assignments
                ):
                    continue
                manager = snap.managers[membership.manager_id]
                members.append(
                    dto.TeamMember(
                        manager=dto.Manager(
                            id=manager.id,
                            name=manager.name,
                            is_active=manager.is_active,
                        ),
                        valid_from=membership.valid_from,
                        valid_to=membership.valid_to,
                    )
                )
            teams.append(dto.Team(id=team.id, name=team.name, members=members))
        return dto.TeamList(items=teams, next_cursor=None)

    def save_assignments(
        self,
        account: Account,
        assignments: Sequence[AssignmentRecord],
        dispatches: Sequence[DispatchRecord] = (),
    ) -> tuple[AssignmentRecord, ...]:
        self.policy.require_supervisor(account)
        with self.repository.lock:
            catalog = self.catalog.snapshot()
            if not catalog.available:
                raise AppError(
                    503, dto.ErrorCode.SOURCE_UNAVAILABLE, "Расписание недоступно"
                )
            merged = dict(catalog.dispatches)
            merged.update({d.id: d for d in dispatches})
            for dispatch in dispatches:
                old_dispatch = catalog.dispatches.get(dispatch.id)
                if not self.policy.permits_location(account, dispatch.location_id):
                    raise not_found()
                if old_dispatch and not self.policy.permits_location(
                    account, old_dispatch.location_id
                ):
                    raise not_found()
            for assignment in assignments:
                target_dispatch = merged.get(assignment.dispatch_id)
                if target_dispatch is None or not self.policy.permits_location(
                    account, target_dispatch.location_id
                ):
                    raise not_found()
                old = catalog.assignments.get(assignment.id)
                if old:
                    old_dispatch = catalog.dispatches[old.dispatch_id]
                    if not self.policy.permits_location(
                        account, old_dispatch.location_id
                    ):
                        raise not_found()
                for sid in assignment.work_session_ids:
                    self.policy.session(account, sid)
            try:
                self.catalog.replace_schedule(assignments, dispatches)
            except ValueError:
                raise AppError(
                    422, dto.ErrorCode.INVALID_CONTENT, "Некорректное расписание"
                ) from None
            return tuple(deepcopy(assignments))
