"""Local Signal HTTP composition root. Domain rules remain in Python services."""

from __future__ import annotations

import re
from argparse import ArgumentParser
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Annotated, TypeVar, cast

from fastapi import Depends, FastAPI, Query, Request, Response
from pydantic import BeforeValidator

from . import dto
from .catalog import (
    SESSION_COOKIE,
    AccessPolicy,
    Account,
    CatalogService,
    DemoSessionService,
)
from .clock import FrozenClock
from .errors import AppError
from .fixtures import DemoData, create_demo_data
from .http_support import (
    CursorPager,
    RequestBoundary,
    error_response,
    install_error_handlers,
    request_id,
)
from .ports import Clock
from .queries import CollectionQueries, DialogueQueries
from .spa import mount_frontend
from .work import WorkSessionService

T = TypeVar("T")
Limit = Annotated[int, Query(ge=1, le=100)]


def _canonical_date(value: object) -> date:
    """Validate raw HTTP text before permissive Pydantic date coercion."""
    if (
        not isinstance(value, str)
        or re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value) is None
    ):
        raise ValueError("Expected YYYY-MM-DD")
    return date.fromisoformat(value)


CanonicalDate = Annotated[date, BeforeValidator(_canonical_date)]


@dataclass(frozen=True)
class Settings:
    max_upload_bytes: int = 20 * 1024 * 1024
    allowed_origins: tuple[str, ...] = (
        "http://127.0.0.1:8787",
        "http://localhost:8787",
        "http://127.0.0.1:5173",
        "http://localhost:5173",
    )

    def __post_init__(self) -> None:
        if self.max_upload_bytes <= 0:
            raise ValueError("max_upload_bytes must be positive")


@dataclass
class Services:
    data: DemoData
    clock: Clock
    auth: DemoSessionService
    policy: AccessPolicy
    catalog: CatalogService
    work: WorkSessionService
    collections: CollectionQueries
    dialogues: DialogueQueries
    pager: CursorPager


def current_account(request: Request) -> Account:
    services = cast(Services, request.app.state.services)
    return services.auth.resolve(request.cookies.get(SESSION_COOKIE))


CurrentAccount = Annotated[Account, Depends(current_account)]


def create_services(data: DemoData, clock: Clock) -> Services:
    repository = data.repository
    policy = AccessPolicy(repository, data.catalog)
    attributes = {row.dialogue_id: row for row in data.sources.attributes.records}
    catalog = CatalogService(repository, data.catalog, policy)
    work = WorkSessionService(repository, data.catalog, policy, clock)
    return Services(
        data=data,
        clock=clock,
        auth=DemoSessionService(repository, data.accounts),
        policy=policy,
        catalog=catalog,
        work=work,
        collections=CollectionQueries(repository, catalog, work),
        dialogues=DialogueQueries(repository, policy, attributes=lambda: attributes),
        pager=CursorPager(),
    )


def create_app(
    *,
    data: DemoData | None = None,
    clock: Clock | None = None,
    settings: Settings | None = None,
    frontend_directory: Path | None = None,
) -> FastAPI:
    config = settings or Settings()
    services = create_services(data or create_demo_data(), clock or FrozenClock())
    app = FastAPI(title="SkyNet Signal", version="2.0.0")
    app.state.services = services
    install_error_handlers(app)
    app.add_middleware(
        RequestBoundary,
        max_body_bytes=config.max_upload_bytes + 64 * 1024,
        allowed_origins=config.allowed_origins,
    )

    @app.exception_handler(AppError)
    async def domain_error(request: Request, error: AppError):
        return error_response(
            error.status, error.code, error.message, request_id(request)
        )

    def paginate(
        collection: dto.Page[T],
        request: Request,
        *,
        cursor: str | None,
        limit: int,
        identity: str,
    ) -> dto.Page[T]:
        filters = sorted(
            (key, value)
            for key, value in request.query_params.multi_items()
            if key not in {"cursor", "limit"}
        )
        page = services.pager.page(
            collection.items,
            purpose=f"{identity}:{request.url.path}:{filters!r}",
            cursor=cursor,
            limit=limit,
        )
        # Preserve concrete Page subtypes and their coverage fields.
        return collection.model_copy(
            update={"items": page.items, "next_cursor": page.next_cursor}
        )

    @app.get("/health", include_in_schema=False)
    def health():
        return {"status": "ok", "source": "demo"}

    @app.get(
        "/api/v2/demo/accounts",
        response_model=dto.DemoAccountList,
        operation_id="listDemoAccounts",
    )
    def accounts(request: Request, cursor: str | None = None, limit: Limit = 50):
        return paginate(
            services.auth.accounts(),
            request,
            cursor=cursor,
            limit=limit,
            identity="public-demo-accounts",
        )

    @app.post(
        "/api/v2/demo/session",
        response_model=dto.Me,
        operation_id="createDemoSession",
    )
    def sign_in(body: dto.DemoSessionRequest, request: Request, response: Response):
        token, me = services.auth.create(body.account_id)
        old = request.cookies.get(SESSION_COOKIE)
        if old:
            services.auth.revoke(old)
        response.set_cookie(
            SESSION_COOKIE,
            token,
            httponly=True,
            samesite="lax",
            secure=request.url.scheme == "https",
            path="/",
        )
        return me

    @app.get("/api/v2/me", response_model=dto.Me, operation_id="getMe")
    def me(request: Request):
        return services.auth.me(request.cookies.get(SESSION_COOKIE))

    @app.get(
        "/api/v2/locations",
        response_model=dto.LocationList,
        operation_id="listLocations",
    )
    def locations(
        request: Request,
        account: CurrentAccount,
        cursor: str | None = None,
        limit: Limit = 50,
    ):
        return paginate(
            services.catalog.locations(account),
            request,
            cursor=cursor,
            limit=limit,
            identity=account.id,
        )

    @app.get(
        "/api/v2/locations/{id}/dispatches",
        response_model=dto.DispatchList,
        operation_id="listLocationDispatches",
    )
    def dispatches(
        id: str,
        request: Request,
        account: CurrentAccount,
        from_date: CanonicalDate | None = Query(default=None, alias="from"),
        to_date: CanonicalDate | None = Query(default=None, alias="to"),
        cursor: str | None = None,
        limit: Limit = 50,
    ):
        return paginate(
            services.collections.dispatches(
                account, id, from_date=from_date, to_date=to_date
            ),
            request,
            cursor=cursor,
            limit=limit,
            identity=account.id,
        )

    @app.get("/api/v2/teams", response_model=dto.TeamList, operation_id="listTeams")
    def teams(
        request: Request,
        account: CurrentAccount,
        cursor: str | None = None,
        limit: Limit = 50,
    ):
        return paginate(
            services.catalog.teams(account),
            request,
            cursor=cursor,
            limit=limit,
            identity=account.id,
        )

    @app.get(
        "/api/v2/managers", response_model=dto.ManagerList, operation_id="listManagers"
    )
    def managers(
        request: Request,
        account: CurrentAccount,
        cursor: str | None = None,
        limit: Limit = 50,
    ):
        return paginate(
            services.catalog.managers(account),
            request,
            cursor=cursor,
            limit=limit,
            identity=account.id,
        )

    @app.get(
        "/api/v2/mobile-offices",
        response_model=dto.MobileOfficeList,
        operation_id="listMobileOffices",
    )
    def mobile_offices(
        request: Request,
        account: CurrentAccount,
        cursor: str | None = None,
        limit: Limit = 50,
    ):
        return paginate(
            services.catalog.mobile_offices(account),
            request,
            cursor=cursor,
            limit=limit,
            identity=account.id,
        )

    @app.get(
        "/api/v2/assignments",
        response_model=dto.AssignmentList,
        operation_id="listAssignments",
    )
    def assignments(
        request: Request,
        account: CurrentAccount,
        dispatch_id: dto.OpaqueId | None = Query(default=None, alias="dispatchId"),
        manager_id: dto.BigIntId | None = Query(default=None, alias="managerId"),
        from_date: CanonicalDate | None = Query(default=None, alias="from"),
        to_date: CanonicalDate | None = Query(default=None, alias="to"),
        cursor: str | None = None,
        limit: Limit = 50,
    ):
        return paginate(
            services.collections.assignments(
                account,
                dispatch_id=dispatch_id,
                manager_id=manager_id,
                from_date=from_date,
                to_date=to_date,
            ),
            request,
            cursor=cursor,
            limit=limit,
            identity=account.id,
        )

    @app.get(
        "/api/v2/work-sessions",
        response_model=dto.WorkSessionList,
        operation_id="listWorkSessions",
    )
    def sessions(
        request: Request,
        account: CurrentAccount,
        location_id: dto.BigIntId | None = Query(default=None, alias="locationId"),
        dispatch_id: dto.OpaqueId | None = Query(default=None, alias="dispatchId"),
        manager_id: dto.BigIntId | None = Query(default=None, alias="managerId"),
        assignment_id: dto.OpaqueId | None = Query(default=None, alias="assignmentId"),
        from_date: CanonicalDate | None = Query(default=None, alias="from"),
        to_date: CanonicalDate | None = Query(default=None, alias="to"),
        cursor: str | None = None,
        limit: Limit = 50,
    ):
        return paginate(
            services.collections.sessions(
                account,
                location_id=location_id,
                dispatch_id=dispatch_id,
                manager_id=manager_id,
                assignment_id=assignment_id,
                from_date=from_date,
                to_date=to_date,
            ),
            request,
            cursor=cursor,
            limit=limit,
            identity=account.id,
        )

    @app.post(
        "/api/v2/work-sessions",
        response_model=dto.WorkSessionListItem,
        operation_id="openWorkSession",
    )
    def open_session(body: dto.OpenWorkSessionRequest, account: CurrentAccount):
        session = services.work.open(account, body.assignment_id)
        return next(
            item for item in services.work.list(account).items if item.id == session.id
        )

    @app.post(
        "/api/v2/work-sessions/{id}/close",
        response_model=dto.WorkSessionListItem,
        operation_id="closeWorkSession",
    )
    def close_session(id: str, account: CurrentAccount):
        session = services.work.close(account, id)
        return next(
            item for item in services.work.list(account).items if item.id == session.id
        )

    @app.get(
        "/api/v2/me/work-sessions/{id}/dialogues",
        response_model=dto.DialogueList,
        operation_id="listMyDialogues",
    )
    def personal_dialogues(
        id: str,
        request: Request,
        account: CurrentAccount,
        cursor: str | None = None,
        limit: Limit = 50,
    ):
        return paginate(
            services.dialogues.list(account, id, personal=True),
            request,
            cursor=cursor,
            limit=limit,
            identity=account.id,
        )

    @app.get(
        "/api/v2/work-sessions/{id}/dialogues",
        response_model=dto.DialogueList,
        operation_id="listSessionDialogues",
    )
    def session_dialogues(
        id: str,
        request: Request,
        account: CurrentAccount,
        cursor: str | None = None,
        limit: Limit = 50,
    ):
        return paginate(
            services.dialogues.list(account, id),
            request,
            cursor=cursor,
            limit=limit,
            identity=account.id,
        )

    @app.get(
        "/api/v2/dialogues/{id}/review",
        response_model=dto.DialogueReview,
        operation_id="getDialogueReview",
    )
    def dialogue_review(id: str, account: CurrentAccount):
        return services.dialogues.review(account, id)

    if frontend_directory is not None:
        mount_frontend(app, frontend_directory)
    return app


def main() -> None:
    import uvicorn

    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--frontend", type=Path, default=None)
    args = parser.parse_args()
    app = create_app(
        frontend_directory=args.frontend,
        settings=Settings(
            allowed_origins=(
                f"http://127.0.0.1:{args.port}",
                f"http://localhost:{args.port}",
                "http://127.0.0.1:5173",
                "http://localhost:5173",
            )
        ),
    )
    uvicorn.run(app, host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
