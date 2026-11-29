"""Composition of the real analyzer, PostgreSQL, audio service and Signal UI."""

import os
from pathlib import Path

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import create_engine

from skynet_llm.db import Base

from . import dto
from .catalog import SESSION_COOKIE, DemoCatalog
from .clock import SystemClock, work_date
from .domain import LocationRecord, ManagerRecord, WorkSessionRecord
from .errors import AppError, forbidden, not_found
from .http_support import replace_session
from .ports import CommercialSources, DialogueAttributes, Source
from .sql_repository import SQLRepository


class ProductionData:
    def __init__(self, repository):
        self.repository = repository
        with repository.atomic():
            snap = repository.snapshot()
            if not snap.managers:
                repository.insert(
                    ManagerRecord(
                        id=repository.next_id("managers"),
                        external_id="manager-001",
                        name=os.getenv("SIGNAL_MANAGER_NAME", "Менеджер"),
                    )
                )
            if not snap.locations:
                repository.insert(
                    LocationRecord(
                        id=repository.next_id("locations"),
                        settlement=os.getenv("SIGNAL_LOCATION", "Точка SkyNet"),
                    )
                )
        snap = repository.snapshot()
        self.catalog = DemoCatalog(
            repository,
            teams=[],
            memberships=[],
            dispatches=[],
            assignments=[],
            mobile_offices={
                s.mobile_office_id: s.mobile_office_id
                for s in snap.work_sessions.values()
            }
            | {"office-1": "Мобильный офис"},
            version="live-catalog-1",
        )
        self.accounts = ()

    @property
    def sources(self):
        # Connection and billing facts require real external events, never guesses.
        return CommercialSources(
            attributes=Source(
                tuple(
                    DialogueAttributes(
                        dialogue_id=d.id,
                        client_type=dto.ClientType.NEW
                        if d.outcome
                        in {
                            dto.Outcome.APPLICATION_CREATED,
                            dto.Outcome.APPLICATION_DECLINED,
                        }
                        else dto.ClientType.EXISTING
                        if d.outcome == dto.Outcome.CONTRACT_TERMINATION
                        else dto.ClientType.UNKNOWN,
                    )
                    for d in self.repository.snapshot().dialogues.values()
                )
            ),
            applications=Source(available=False),
            activations=Source(available=False),
            disconnections=Source(available=False),
        )


class RuntimeWork:
    def __init__(self, services):
        self.repository = services.data.repository
        self.catalog = services.data.catalog
        self.policy = services.policy
        self.clock = services.clock

    def context(self, account):
        from . import microphone

        snap = self.repository.snapshot()
        sessions = self.policy.allowed_sessions(account, snap)
        managers = {s.manager_id for s in sessions} | {account.manager_id}
        locations = {s.location_id for s in sessions}
        return {
            "mode": "production",
            "microphone": (
                microphone.status(manager_session_ids={s.id for s in sessions})
                if os.getenv("SIGNAL_MICROPHONE_CONTROL") == "1"
                else None
            ),
            "managers": [
                {"id": m.id, "name": m.name, "isActive": m.is_active}
                for m in snap.managers.values()
                if account.global_supervisor or m.id in managers
            ],
            "locations": [
                {
                    "id": location.id,
                    "name": location.settlement,
                    "district": location.district,
                }
                for location in snap.locations.values()
                if self.policy.permits_location(account, location.id)
                or location.id in locations
                or account.role == dto.Role.MANAGER
            ],
            "sessions": [
                {
                    "id": s.id,
                    "managerId": s.manager_id,
                    "locationId": s.location_id,
                    "startedAt": s.started_at,
                    "endedAt": s.ended_at,
                }
                for s in sessions
            ],
        }

    def start(self, account, body: dto.StartSession):
        from . import microphone

        repo = self.repository
        with repo.atomic():
            snap = repo.snapshot()
            self.policy.check_account(account, snap)
            manager_id = (
                account.manager_id
                if account.role == dto.Role.MANAGER
                else body.manager_id
            )
            if account.role == dto.Role.MANAGER and body.manager_id not in (
                None,
                manager_id,
            ):
                raise not_found()
            manager = snap.managers.get(manager_id or "")
            if manager is None or not manager.is_active:
                raise AppError(422, dto.ErrorCode.INVALID_CONTENT, "Выберите менеджера")
            if (
                account.role == dto.Role.SUPERVISOR
                and not account.global_supervisor
                and not any(
                    s.manager_id == manager.id
                    for s in self.policy.allowed_sessions(account, snap)
                )
            ):
                raise not_found()
            name = body.manager_name.strip()
            if name != manager.name and not account.global_supervisor:
                raise forbidden()
            # A session owns manager/place; clients never reassign existing visits.
            existing = next(
                (
                    s
                    for s in snap.work_sessions.values()
                    if s.manager_id == manager.id and s.ended_at is None
                ),
                None,
            )
            if existing:
                self.policy.session(account, existing.id, snap)
                if work_date(existing.started_at) != work_date(self.clock.now()):
                    raise AppError(
                        409,
                        dto.ErrorCode.CONFLICT,
                        "Сначала завершите предыдущую смену",
                    )
                if os.getenv("SIGNAL_MICROPHONE_CONTROL") == "1":
                    microphone.start(existing, manager)
                return {"id": existing.id, "existing": True}
            location = next(
                (
                    candidate
                    for candidate in snap.locations.values()
                    if candidate.settlement == body.settlement.strip()
                    and candidate.district == body.district
                ),
                None,
            )
            if location is None:
                if not account.global_supervisor:
                    raise forbidden()
                location = LocationRecord(
                    id=repo.next_id("locations"),
                    settlement=body.settlement.strip(),
                    district=body.district,
                )
                repo.insert(location)
            if account.role == dto.Role.SUPERVISOR and not self.policy.permits_location(
                account, location.id
            ):
                raise not_found()
            if name != manager.name:
                repo.update_manager(manager.model_copy(update={"name": name}))
            session = WorkSessionRecord(
                id=repo.next_id("work_sessions"),
                manager_id=manager.id,
                location_id=location.id,
                mobile_office_id=body.mobile_office_id,
                started_at=self.clock.now(),
            )
            repo.insert(session)
            if os.getenv("SIGNAL_MICROPHONE_CONTROL") == "1":
                microphone.start(session, manager)
            self.catalog._offices[body.mobile_office_id] = body.mobile_office_id
            return {"id": session.id, "existing": False}

    def close(self, account, session_id: str):
        from . import microphone

        repo = self.repository
        with repo.atomic():
            session = self.policy.session(account, session_id)
            if session.ended_at is None:
                repo.update_session(
                    WorkSessionRecord.model_validate(
                        {**session.model_dump(), "ended_at": self.clock.now()}
                    )
                )
            if os.getenv("SIGNAL_MICROPHONE_CONTROL") == "1":
                microphone.stop(session_id)
        return {"id": session_id, "closed": True}


def mount_runtime(app, services, current_account, *, enabled=True):
    def require_production():
        if not enabled:
            raise not_found()

    router = APIRouter(dependencies=[Depends(require_production)])
    work = RuntimeWork(services)

    @router.post("/api/v2/login", response_model=dto.Me, operation_id="login")
    def login(body: dto.LoginRequest, request: Request, response: Response):
        address = request.client.host if request.client else "unknown"
        token, me = services.auth.create(body.login, body.password, address=address)
        replace_session(services.auth, request, response, token)
        return me

    @router.post(
        "/api/v2/runtime/managers/{id}/password",
        response_model=dto.IssuedPassword,
        operation_id="issueManagerPassword",
    )
    def issue_password(id: dto.BigIntId, account=Depends(current_account)):
        return services.auth.issue(account, id)

    @router.post(
        "/api/v2/runtime/managers/{id}/deactivate",
        response_model=dto.Manager,
        operation_id="deactivateManager",
    )
    def deactivate(id: dto.BigIntId, account=Depends(current_account)):
        return services.auth.deactivate(account, id)

    @router.get(
        "/api/v2/runtime/context",
        response_model=dto.RuntimeContext,
        operation_id="getRuntimeContext",
    )
    def context(account=Depends(current_account)):
        return work.context(account)

    @router.post(
        "/api/v2/runtime/session",
        response_model=dto.RuntimeSessionResult,
        operation_id="startRuntimeSession",
    )
    def start(body: dto.StartSession, account=Depends(current_account)):
        return work.start(account, body)

    @router.post(
        "/api/v2/runtime/sessions/{session_id}/close",
        response_model=dto.RuntimeSessionResult,
        operation_id="closeRuntimeSession",
    )
    def close(session_id: str, account=Depends(current_account)):
        return work.close(account, session_id)

    @router.post(
        "/api/v2/logout", response_model=dto.LogoutResult, operation_id="logout"
    )
    def logout(request: Request, response: Response):
        services.auth.revoke(request.cookies.get(SESSION_COOKIE, ""))
        response.delete_cookie(SESSION_COOKIE, path="/")
        return {"ok": True}

    app.include_router(router)


def main():
    import uvicorn
    from dotenv import load_dotenv

    from .app import Settings, create_app

    load_dotenv(encoding="utf-8-sig", interpolate=False)
    url = os.environ["DATABASE_URL"]
    engine = create_engine(url, pool_pre_ping=True)
    Base.metadata.create_all(engine)
    repository = SQLRepository(engine)
    data = ProductionData(repository)
    app = create_app(
        data=data,
        clock=SystemClock(),
        production=True,
        settings=Settings(max_upload_bytes=64 * 1024 * 1024),
        frontend_directory=Path(os.getenv("FRONTEND_DIR", "frontend/dist")),
    )
    uvicorn.run(
        app,
        host=os.getenv("SIGNAL_HOST", "127.0.0.1"),
        port=int(os.getenv("SIGNAL_PORT", "8787")),
    )


if __name__ == "__main__":
    main()
