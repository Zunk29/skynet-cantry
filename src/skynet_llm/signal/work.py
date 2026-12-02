"""Assignment-driven work session operations; neither reports nor HTTP handlers."""

from datetime import date

from . import dto
from .catalog import AccessPolicy, Account, ScheduleCatalog
from .clock import Clock, aware_utc, work_date
from .domain import WorkSessionRecord
from .errors import AppError, conflict, forbidden, not_found
from .ports import Repository


def session_dto(record: WorkSessionRecord, settlement: str) -> dto.WorkSession:
    return dto.WorkSession(
        id=record.id,
        location_id=record.location_id,
        location_name=settlement,
        mobile_office_id=record.mobile_office_id,
        started_at=record.started_at,
        ended_at=record.ended_at,
    )


class WorkSessionService:
    def __init__(
        self,
        repository: Repository,
        catalog: ScheduleCatalog,
        policy: AccessPolicy,
        clock: Clock,
    ):
        self.repository = repository
        self.catalog = catalog
        self.policy = policy
        self.clock = clock

    def list(
        self,
        account: Account,
        *,
        location_id: str | None = None,
        dispatch_id: str | None = None,
    ) -> dto.WorkSessionList:
        """Authorized unsliced collection; the HTTP boundary owns cursors/limits."""
        self.policy.require_supervisor(account)
        with self.repository.lock:
            snapshot = self.repository.snapshot()
            catalog = self.catalog.snapshot()
            sessions = (
                self.policy.dispatch_sessions(account, dispatch_id, snapshot)
                if dispatch_id is not None
                else self.policy.allowed_sessions(account, snapshot)
            )
            if location_id is not None and (
                location_id not in snapshot.locations
                or not (
                    self.policy.permits_location(account, location_id)
                    or any(s.location_id == location_id for s in sessions)
                )
            ):
                raise not_found()
            assignments = (
                {
                    sid: assignment
                    for assignment in catalog.assignments.values()
                    for sid in assignment.work_session_ids
                }
                if catalog.available
                else {}
            )
            items = []
            for record in sorted(
                sessions, key=lambda s: (s.started_at, int(s.id)), reverse=True
            ):
                if location_id is not None and record.location_id != location_id:
                    continue
                assignment = assignments.get(record.id)
                dispatch = (
                    catalog.dispatches[assignment.dispatch_id] if assignment else None
                )
                manager = snapshot.managers[record.manager_id]
                items.append(
                    dto.WorkSessionListItem(
                        **session_dto(
                            record, snapshot.locations[record.location_id].settlement
                        ).model_dump(),
                        manager_id=manager.id,
                        manager_name=manager.name,
                        assignment_id=assignment.id if assignment else None,
                        dispatch_id=dispatch.id if dispatch else None,
                        team_id=dispatch.team_id if dispatch else None,
                    )
                )
            return dto.WorkSessionList(items=items, next_cursor=None)

    def open(self, account: Account, assignment_id: str) -> dto.WorkSession:
        self.policy.require_supervisor(account)
        with self.catalog.atomic(), self.repository.atomic():
            catalog = self.catalog.snapshot()
            if not catalog.available:
                raise AppError(
                    503, dto.ErrorCode.SOURCE_UNAVAILABLE, "Расписание недоступно"
                )
            assignment = catalog.assignments.get(assignment_id)
            if assignment is None:
                raise not_found()
            dispatch = catalog.dispatches[assignment.dispatch_id]
            if not self.policy.permits_location(account, dispatch.location_id):
                raise not_found()
            snap = self.repository.snapshot()
            manager = snap.managers[assignment.manager_id]
            if not manager.is_active:
                raise forbidden()
            if (manager.id, dispatch.work_date) in snap.finalised_days:
                raise conflict()
            # Idempotent replay uses an existing session, not a clock-based guess.
            for key in assignment.work_session_ids:
                session = snap.work_sessions[key]
                if session.ended_at is None:
                    return session_dto(
                        session, snap.locations[session.location_id].settlement
                    )
            now = aware_utc(self.clock.now())
            if work_date(now) != dispatch.work_date:
                raise conflict()
            record = WorkSessionRecord(
                id=self.repository.next_id("work_sessions"),
                manager_id=manager.id,
                location_id=dispatch.location_id,
                mobile_office_id=dispatch.mobile_office_id,
                started_at=now,
            )
            self.repository.insert(record)
            updated = type(assignment)(
                **{
                    **assignment.__dict__,
                    "work_session_ids": assignment.work_session_ids + (record.id,),
                }
            )
            # Validation occurs before catalog commit; no later failing step.
            self.catalog.replace_schedule([updated])
            return session_dto(record, snap.locations[record.location_id].settlement)

    def close(self, account: Account, session_id: str) -> dto.WorkSession:
        self.policy.require_supervisor(account)
        with self.repository.atomic():
            snap = self.repository.snapshot()
            record = self.policy.session(account, session_id, snap)
            if record.ended_at is not None:
                return session_dto(
                    record, snap.locations[record.location_id].settlement
                )
            now = aware_utc(self.clock.now())
            if now < record.started_at or work_date(now) != work_date(
                record.started_at
            ):
                raise conflict()
            updated = WorkSessionRecord(**{**record.__dict__, "ended_at": now})
            self.repository.update_session(updated)
            return session_dto(updated, snap.locations[record.location_id].settlement)

    def finalise_day(self, account: Account, manager_id: str, value: date) -> None:
        """Seal day for M05 before summary reservation; does not calculate a summary."""
        self.policy.require_supervisor(account)
        with self.repository.atomic():
            if value > work_date(self.clock.now()):
                raise conflict()
            snap = self.repository.snapshot()
            sessions = [
                s
                for s in snap.work_sessions.values()
                if s.manager_id == manager_id and work_date(s.started_at) == value
            ]
            if not sessions:
                raise not_found()
            for session in sessions:
                self.policy.session(account, session.id, snap)
            self.repository.finalise_day(manager_id, value)
