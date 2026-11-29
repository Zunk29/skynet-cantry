"""Composition of the real analyzer, PostgreSQL, audio service and Signal UI."""

import hashlib
import hmac
import os
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from secrets import token_urlsafe

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import create_engine

from skynet_llm.db import Base

from . import dto
from .catalog import Account, DemoCatalog, DemoSessionService
from .clock import SystemClock, work_date
from .domain import LocationRecord, ManagerRecord, WorkSessionRecord
from .errors import AppError
from .ports import CommercialSources, DialogueAttributes, Source
from .sql_repository import SQLRepository


class ProductionAuth(DemoSessionService):
    @staticmethod
    def _me(account):
        return dto.Me(
            account_id=account.id,
            name=account.name,
            role=account.role,
            manager_id=account.manager_id,
            source="production",
        )

    def __init__(self, repository, accounts):
        super().__init__(repository, accounts)
        self._passwords = {
            dto.Role.SUPERVISOR: os.environ["SIGNAL_ADMIN_PASSWORD"],
            dto.Role.MANAGER: os.environ["SIGNAL_MANAGER_PASSWORD"],
        }
        if any(not p for p in self._passwords.values()):
            raise ValueError("Signal passwords must not be empty")

    def _current_accounts(self):
        admin_login = os.getenv("SIGNAL_ADMIN_LOGIN", "supervisor")
        manager_login = os.getenv("SIGNAL_MANAGER_LOGIN", "manager-1")
        return {
            admin_login: Account(
                id=admin_login,
                name="Руководитель",
                role=dto.Role.SUPERVISOR,
                allowed_location_ids=None,
            ),
            **{
                (
                    manager_login
                    if row.external_id == "manager-001"
                    else f"manager-{row.id}"
                ): Account(
                    id=manager_login
                    if row.external_id == "manager-001"
                    else f"manager-{row.id}",
                    name=row.name,
                    role=dto.Role.MANAGER,
                    manager_id=row.id,
                )
                for row in self.repository.snapshot().managers.values()
                if row.is_active
            },
        }

    def accounts(self):
        return dto.DemoAccountList(
            items=[
                dto.DemoAccount(
                    id=a.id, name=a.name, role=a.role, manager_id=a.manager_id
                )
                for a in self._current_accounts().values()
            ],
            next_cursor=None,
        )

    def create(self, account_id, password=None):
        account = self._current_accounts().get(account_id)
        if account is None or not hmac.compare_digest(
            (password or "").encode(), self._passwords[account.role].encode()
        ):
            raise AppError(
                401, dto.ErrorCode.UNAUTHENTICATED, "Неверная учётная запись или пароль"
            )
        token = token_urlsafe(32)
        self.repository.set_state(
            "session:" + hashlib.sha256(token.encode()).hexdigest(),
            {
                "account_id": account.id,
                "expires": (datetime.now(UTC) + timedelta(hours=12)).isoformat(),
            },
        )
        return token, self._me(account)

    def resolve(self, token):
        state = self.repository.state(
            "session:" + hashlib.sha256((token or "").encode()).hexdigest(), {}
        )
        account = self._current_accounts().get(state.get("account_id"))
        if account is None or datetime.fromisoformat(state["expires"]) <= datetime.now(
            UTC
        ):
            raise AppError(401, dto.ErrorCode.UNAUTHENTICATED, "Требуется вход")
        self._check_active(account)
        return deepcopy(account)

    def revoke(self, token):
        self.repository.set_state(
            "session:" + hashlib.sha256(token.encode()).hexdigest(), {}
        )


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


def mount_runtime(app, services, current_account, *, enabled=True):
    def require_production():
        if not enabled:
            raise AppError(
                404, dto.ErrorCode.NOT_FOUND, "Раздел недоступен в учебном контуре"
            )

    router = APIRouter(dependencies=[Depends(require_production)])

    @router.get(
        "/api/v2/runtime/context",
        response_model=dto.RuntimeContext,
        operation_id="getRuntimeContext",
    )
    def context(account=Depends(current_account)):
        from . import microphone

        snap = services.data.repository.snapshot()
        return {
            "mode": "production",
            "microphone": microphone.status(
                manager_session_ids={
                    s.id
                    for s in snap.work_sessions.values()
                    if services.policy.permits_session(account, s)
                }
            ),
            "managers": [
                {"id": m.id, "name": m.name, "isActive": m.is_active}
                for m in snap.managers.values()
                if account.role == dto.Role.SUPERVISOR or m.id == account.manager_id
            ],
            "locations": [
                {
                    "id": location.id,
                    "name": location.settlement,
                    "district": location.district,
                }
                for location in snap.locations.values()
            ],
            "sessions": [
                {
                    "id": s.id,
                    "managerId": s.manager_id,
                    "locationId": s.location_id,
                    "startedAt": s.started_at,
                    "endedAt": s.ended_at,
                }
                for s in snap.work_sessions.values()
                if account.role == dto.Role.SUPERVISOR
                or s.manager_id == account.manager_id
            ],
        }

    @router.post(
        "/api/v2/runtime/session",
        response_model=dto.RuntimeSessionResult,
        operation_id="startRuntimeSession",
    )
    def start(body: dto.StartSession, account=Depends(current_account)):
        from . import microphone

        repo = services.data.repository
        with repo.atomic():
            snap = repo.snapshot()
            manager_id = (
                account.manager_id
                if account.role == dto.Role.MANAGER
                else body.manager_id
            )
            manager = snap.managers.get(manager_id or "")
            if manager is None or not manager.is_active:
                raise AppError(422, dto.ErrorCode.INVALID_CONTENT, "Выберите менеджера")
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
                if work_date(existing.started_at) != work_date(services.clock.now()):
                    raise AppError(
                        409,
                        dto.ErrorCode.CONFLICT,
                        "Сначала завершите предыдущую смену",
                    )
                if os.getenv("SIGNAL_MICROPHONE_CONTROL") == "1":
                    microphone.start(existing, manager)
                return {"id": existing.id, "existing": True}
            if not body.manager_name.strip() or not body.settlement.strip():
                raise AppError(
                    422, dto.ErrorCode.INVALID_CONTENT, "Укажите имя и населённый пункт"
                )
            repo._tables["managers"][manager.id] = ManagerRecord.model_validate(
                {**manager.model_dump(), "name": body.manager_name.strip()}
            )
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
                location = LocationRecord(
                    id=repo.next_id("locations"),
                    settlement=body.settlement.strip(),
                    district=body.district,
                )
                repo.insert(location)
            session = WorkSessionRecord(
                id=repo.next_id("work_sessions"),
                manager_id=manager.id,
                location_id=location.id,
                mobile_office_id=body.mobile_office_id,
                started_at=services.clock.now(),
            )
            repo.insert(session)
            if os.getenv("SIGNAL_MICROPHONE_CONTROL") == "1":
                microphone.start(session, manager)
            services.data.catalog._offices[body.mobile_office_id] = (
                body.mobile_office_id
            )
            return {"id": session.id, "existing": False}

    @router.post(
        "/api/v2/runtime/sessions/{session_id}/close",
        response_model=dto.RuntimeSessionResult,
        operation_id="closeRuntimeSession",
    )
    def close(session_id: str, account=Depends(current_account)):
        from . import microphone

        repo = services.data.repository
        with repo.atomic():
            session = services.policy.session(account, session_id)
            if os.getenv("SIGNAL_MICROPHONE_CONTROL") == "1":
                microphone.stop(session_id)
            if session.ended_at is None:
                repo.update_session(
                    session.model_copy(update={"ended_at": services.clock.now()})
                )
        return {"id": session_id, "closed": True}

    @router.post(
        "/api/v2/logout", response_model=dto.LogoutResult, operation_id="logout"
    )
    def logout(request: Request, response: Response):
        services.auth.revoke(request.cookies.get("signal_session", ""))
        response.delete_cookie("signal_session", path="/")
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
