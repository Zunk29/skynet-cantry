"""Local Signal HTTP composition root. Domain rules remain in Python services."""

from __future__ import annotations

import re
from argparse import ArgumentParser
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, TypeVar, cast

from fastapi import BackgroundTasks, Depends, FastAPI, Header, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from pydantic import BeforeValidator, ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from . import dto
from .analysis import AnalysisAdapter, TeachingAnalysisAdapter
from .catalog import (
    SESSION_COOKIE,
    AccessPolicy,
    Account,
    CatalogService,
    DemoSessionService,
)
from .clock import FrozenClock
from .demo_audio import TeachingTranscriptionAdapter
from .errors import AppError
from .fixtures import DemoData, create_demo_data
from .http_support import (
    CursorPager,
    RequestBoundary,
    error_response,
    install_error_handlers,
    request_id,
)
from .import_sources import ImportSourceError, TranscriptionAdapter
from .imports import ImportService
from .ports import Clock
from .queries import CollectionQueries, DialogueQueries
from .report_service import ReportsService
from .spa import mount_frontend
from .summaries import SummaryService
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


def report_query(
    from_date: CanonicalDate | None = Query(default=None, alias="from"),
    to_date: CanonicalDate | None = Query(default=None, alias="to"),
    dispatch_id: dto.OpaqueId | None = Query(default=None, alias="dispatchId"),
    as_of: datetime | None = Query(default=None, alias="asOf"),
) -> dto.DateRangeQuery:
    try:
        return dto.DateRangeQuery.model_validate(
            {"from": from_date, "to": to_date, "dispatchId": dispatch_id, "asOf": as_of}
        )
    except ValidationError:
        raise AppError(
            400, dto.ErrorCode.INVALID_FILTER, "Некорректные параметры запроса"
        ) from None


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
    imports: ImportService
    reports: ReportsService
    summaries: SummaryService


def current_account(request: Request) -> Account:
    services = cast(Services, request.app.state.services)
    return services.auth.resolve(request.cookies.get(SESSION_COOKIE))


CurrentAccount = Annotated[Account, Depends(current_account)]


def create_services(
    data: DemoData,
    clock: Clock,
    *,
    max_upload_bytes: int = 20 * 1024 * 1024,
    production: bool = False,
) -> Services:
    repository = data.repository
    policy = AccessPolicy(repository, data.catalog)
    catalog = CatalogService(repository, data.catalog, policy)
    work = WorkSessionService(repository, data.catalog, policy, clock)
    importer: type[ImportService]
    analysis_adapter: AnalysisAdapter
    transcriber: TranscriptionAdapter
    if production:
        from skynet_llm.transport import configured_transport

        from .durable_imports import DurableImportService
        from .real_adapters import ProductionAnalysisAdapter, WhisperTranscriber

        importer = DurableImportService
        analysis_adapter = ProductionAnalysisAdapter(configured_transport())
        transcriber = WhisperTranscriber()
    else:
        importer = ImportService
        analysis_adapter = TeachingAnalysisAdapter()
        transcriber = TeachingTranscriptionAdapter()
    imports = importer(
        repository,
        policy,
        clock,
        analysis_adapter,
        transcriber,
        max_upload_bytes=max_upload_bytes,
        analysis_timeout=600.0 if production else 30.0,
        transcription_timeout=1800.0 if production else 30.0,
    )

    def attributes():
        source = data.sources.attributes
        return {
            **(
                {row.dialogue_id: row for row in source.records}
                if source.available
                else {}
            ),
            **imports.attributes(),
        }

    dialogues = DialogueQueries(
        repository,
        policy,
        attributes=attributes,
        analysis_state=imports.status_for_dialogue,
    )
    reports = ReportsService(
        repository,
        data.catalog,
        policy,
        clock,
        lambda: data.sources,
        extra_attributes=imports.attributes,
        dialogue_item=dialogues.item,
        analysis_state=imports.status_for_dialogue,
        source="production" if production else "demo",
    )
    if production:
        from .production import ProductionAuth

        auth: DemoSessionService = ProductionAuth(repository, data.accounts)
    else:
        auth = DemoSessionService(repository, data.accounts)
    return Services(
        data=data,
        clock=clock,
        auth=auth,
        policy=policy,
        catalog=catalog,
        work=work,
        collections=CollectionQueries(repository, catalog, work),
        dialogues=dialogues,
        pager=CursorPager(),
        imports=imports,
        reports=reports,
        summaries=SummaryService(
            repository, policy, work, clock, reports, pending_jobs=imports
        ),
    )


def create_app(
    *,
    data: DemoData | None = None,
    clock: Clock | None = None,
    settings: Settings | None = None,
    frontend_directory: Path | None = None,
    seed_demo: bool = False,
    production: bool = False,
) -> FastAPI:
    """Explicit data is never seeded; CLI opts into validated teaching analyses."""
    config = settings or Settings()
    services = create_services(
        data or create_demo_data(),
        clock or FrozenClock(),
        max_upload_bytes=config.max_upload_bytes,
        production=production,
    )
    if seed_demo and data is None:
        from .bootstrap import seed_demo_analyses

        seed_demo_analyses(services)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if production:
            from .durable_imports import DurableImportService

            assert isinstance(services.imports, DurableImportService)
            services.imports.resume()
        try:
            yield
        finally:
            services.imports.close(wait=True)

    app = FastAPI(title="SkyNet Signal", version="2.0.0", lifespan=lifespan)
    app.state.services = services
    install_error_handlers(app)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, error: RequestValidationError):
        filters = any(
            item["loc"] and item["loc"][0] in {"query", "path"}
            for item in error.errors()
        )
        return error_response(
            400 if filters else 422,
            dto.ErrorCode.INVALID_FILTER if filters else dto.ErrorCode.INVALID_CONTENT,
            "Некорректные параметры запроса"
            if filters
            else "Проверьте содержимое запроса",
            request_id(request),
        )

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

    @app.exception_handler(ImportSourceError)
    async def source_error(request: Request, error: ImportSourceError):
        code = {
            413: dto.ErrorCode.PAYLOAD_TOO_LARGE,
            415: dto.ErrorCode.UNSUPPORTED_MEDIA_TYPE,
        }.get(error.status, dto.ErrorCode.INVALID_CONTENT)
        return error_response(error.status, code, error.message, request_id(request))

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
        return {"status": "ok", "source": "production" if production else "demo"}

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
        token, me = (
            services.auth.create(body.account_id, body.password)
            if production
            else services.auth.create(body.account_id)
        )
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

    @app.get(
        "/api/v2/me/work", response_model=dto.WorkContext, operation_id="getMyWork"
    )
    def my_work(account: CurrentAccount):
        return services.reports.work_context(account)

    @app.get(
        "/api/v2/locations/{id}/overview",
        response_model=dto.Overview,
        operation_id="getLocationOverview",
    )
    def location_overview(
        id: dto.BigIntId,
        account: CurrentAccount,
        query: Annotated[dto.DateRangeQuery, Depends(report_query)],
    ):
        return services.reports.location_overview(account, id, query)

    @app.get(
        "/api/v2/teams/{id}/overview",
        response_model=dto.TeamOverview,
        operation_id="getTeamOverview",
    )
    def team_overview(
        id: dto.OpaqueId,
        account: CurrentAccount,
        query: Annotated[dto.DateRangeQuery, Depends(report_query)],
    ):
        return services.reports.team_overview(account, id, query)

    @app.get(
        "/api/v2/managers/{id}/profile",
        response_model=dto.ManagerProfile,
        operation_id="getManagerProfile",
    )
    def manager_profile(
        id: dto.BigIntId,
        account: CurrentAccount,
        query: Annotated[dto.DateRangeQuery, Depends(report_query)],
    ):
        return services.reports.manager_profile(account, id, query)

    def evidence(
        scope: dto.ScopeKind,
        id: str,
        request: Request,
        account: Account,
        query: dto.DateRangeQuery,
        reason_code: str | None,
        kind: dto.LossKind | None,
        cursor: str | None,
        limit: int,
    ):
        return paginate(
            services.reports.loss_evidence(
                account, scope, id, query, reason_code, kind
            ),
            request,
            cursor=cursor,
            limit=limit,
            identity=account.id,
        )

    @app.get(
        "/api/v2/locations/{id}/losses/evidence",
        response_model=dto.LossEvidenceList,
        operation_id="listLocationsLossEvidence",
    )
    def location_evidence(
        id: dto.BigIntId,
        request: Request,
        account: CurrentAccount,
        query: Annotated[dto.DateRangeQuery, Depends(report_query)],
        reason_code: str | None = Query(default=None, alias="reasonCode"),
        kind: dto.LossKind | None = None,
        cursor: str | None = None,
        limit: Limit = 50,
    ):
        return evidence(
            dto.ScopeKind.LOCATION,
            id,
            request,
            account,
            query,
            reason_code,
            kind,
            cursor,
            limit,
        )

    @app.get(
        "/api/v2/teams/{id}/losses/evidence",
        response_model=dto.LossEvidenceList,
        operation_id="listTeamsLossEvidence",
    )
    def team_evidence(
        id: dto.OpaqueId,
        request: Request,
        account: CurrentAccount,
        query: Annotated[dto.DateRangeQuery, Depends(report_query)],
        reason_code: str | None = Query(default=None, alias="reasonCode"),
        kind: dto.LossKind | None = None,
        cursor: str | None = None,
        limit: Limit = 50,
    ):
        return evidence(
            dto.ScopeKind.TEAM,
            id,
            request,
            account,
            query,
            reason_code,
            kind,
            cursor,
            limit,
        )

    @app.post(
        "/api/v2/imports",
        response_model=dto.ImportJob,
        status_code=202,
        operation_id="createImport",
    )
    async def create_import(
        request: Request,
        account: CurrentAccount,
        background_tasks: BackgroundTasks,
        idempotency_key: str = Header(alias="Idempotency-Key"),
    ):
        services.policy.require_supervisor(account)
        async with request.form() as form:
            session_id = str(form.get("workSessionId", ""))
            services.policy.session(account, session_id)
            upload = form.get("file")
            if not isinstance(upload, UploadFile):
                raise AppError(422, dto.ErrorCode.INVALID_CONTENT, "Нужен файл")
            source_at = form.get("sourceOccurredAt")
            filename = upload.filename or ""
            content = await upload.read()
            if filename.lower().endswith(".zip"):
                from .archive import unpack_visits
                from .real_adapters import WhisperTranscriber

                content = await run_in_threadpool(
                    unpack_visits,
                    content,
                    str(source_at) if source_at else None,
                    mode=str(form.get("archiveMode", "text")),
                    transcriber=WhisperTranscriber() if production else None,
                )
                filename = "archive.json"
            job = await run_in_threadpool(
                services.imports.create,
                account,
                session_id,
                filename,
                content,
                idempotency_key,
                str(source_at) if source_at is not None else None,
            )
        background_tasks.add_task(services.imports.process, job.id)
        return job

    @app.get(
        "/api/v2/imports/{id}", response_model=dto.ImportJob, operation_id="getImport"
    )
    def get_import(id: str, account: CurrentAccount):
        return services.imports.get(account, id)

    @app.post(
        "/api/v2/imports/{id}/retry",
        response_model=dto.ImportJob,
        status_code=202,
        operation_id="retryImport",
    )
    def retry_import(
        id: str, account: CurrentAccount, background_tasks: BackgroundTasks
    ):
        job = services.imports.retry(account, id)
        if job.status not in {dto.ImportStatus.QUEUED, dto.ImportStatus.PROCESSING}:
            raise AppError(409, dto.ErrorCode.CONFLICT, "Нет сегментов для повтора")
        background_tasks.add_task(services.imports.process, job.id)
        return job

    @app.post(
        "/api/v2/managers/{id}/daily-summaries/{date}/finalize",
        response_model=dto.SummaryJob,
        status_code=202,
        operation_id="finalizeManagerDay",
    )
    def finalize_daily(id: dto.BigIntId, date: CanonicalDate, account: CurrentAccount):
        return services.summaries.finalize_daily(account, id, date)

    @app.post(
        "/api/v2/locations/{id}/weekly-summaries/{weekStart}/finalize",
        response_model=dto.SummaryJob,
        status_code=202,
        operation_id="finalizeLocationWeek",
    )
    def finalize_weekly(
        id: dto.BigIntId, weekStart: CanonicalDate, account: CurrentAccount
    ):
        return services.summaries.finalize_weekly(account, id, weekStart)

    from .production import mount_runtime

    mount_runtime(app, services, current_account, enabled=production)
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
        seed_demo=True,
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
