"""HTTP boundary helpers; authorization and domain transitions live in services."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
from collections.abc import Sequence
from threading import BoundedSemaphore
from typing import TypeVar
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .catalog import SESSION_COOKIE
from .dto import ApiError, ErrorCode, ErrorResponse, Page, PageQuery

LOG = logging.getLogger("skynet.signal.http")
T = TypeVar("T")
API_PREFIX = "/api/v2"


def replace_session(auth, request: Request, response: Response, token: str) -> None:
    old = request.cookies.get(SESSION_COOKIE)
    if old:
        auth.revoke(old)
    response.set_cookie(
        SESSION_COOKIE,
        token,
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https",
        path="/",
    )


class BoundaryError(Exception):
    """A safe, intentional HTTP rejection, never an arbitrary adapter exception."""

    def __init__(self, status: int, code: ErrorCode, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def error_response(
    status: int, code: ErrorCode, message: str, request_id: str
) -> JSONResponse:
    body = ErrorResponse(
        error=ApiError(code=code, message=message, request_id=request_id)
    )
    return JSONResponse(
        status_code=status,
        content=body.model_dump(mode="json", by_alias=True),
        headers={"X-Request-ID": request_id, "Cache-Control": "no-store"},
    )


def request_id(request: Request) -> str:
    return str(getattr(request.state, "request_id", uuid4().hex))


def install_error_handlers(app: FastAPI) -> None:
    """Install one v2 envelope, without echoing inputs or adapter diagnostics."""

    @app.exception_handler(BoundaryError)
    async def boundary_handler(request: Request, error: BoundaryError):
        return error_response(
            error.status, error.code, error.message, request_id(request)
        )

    @app.exception_handler(RequestValidationError)
    async def validation_handler(request: Request, error: RequestValidationError):
        invalid_query = any(
            item["loc"] and item["loc"][0] == "query" for item in error.errors()
        )
        return error_response(
            400 if invalid_query else 422,
            ErrorCode.INVALID_FILTER if invalid_query else ErrorCode.INVALID_CONTENT,
            "Некорректные параметры запроса"
            if invalid_query
            else "Проверьте содержимое запроса",
            request_id(request),
        )

    @app.exception_handler(HTTPException)
    async def http_handler(request: Request, error: HTTPException):
        errors = {
            400: (ErrorCode.INVALID_FILTER, "Некорректные параметры запроса"),
            401: (ErrorCode.UNAUTHENTICATED, "Требуется вход"),
            403: (ErrorCode.FORBIDDEN, "Операция недоступна"),
            404: (ErrorCode.NOT_FOUND, "Объект не найден"),
            409: (ErrorCode.CONFLICT, "Операция конфликтует с текущим состоянием"),
            413: (ErrorCode.PAYLOAD_TOO_LARGE, "Превышен допустимый размер файла"),
            415: (ErrorCode.UNSUPPORTED_MEDIA_TYPE, "Неподдерживаемый формат"),
            422: (ErrorCode.INVALID_CONTENT, "Непригодное содержимое"),
        }
        code, message = errors.get(
            error.status_code, (ErrorCode.INVALID_CONTENT, "Запрос не поддерживается")
        )
        return error_response(error.status_code, code, message, request_id(request))

    @app.exception_handler(Exception)
    async def unexpected_handler(request: Request, error: Exception):
        identifier = request_id(request)
        # Do not log exception messages, filenames, bodies or traceback: adapters
        # can put source transcripts or credentials in them.
        LOG.error(
            "request_id=%s stage=http code=internal_error type=%s",
            identifier,
            type(error).__name__,
        )
        return error_response(
            500,
            ErrorCode.INTERNAL_ERROR,
            "Не удалось выполнить запрос. Попробуйте ещё раз",
            identifier,
        )


class RequestBoundary:
    """Bound streamed uploads and reject browser cross-origin mutations.

    `allowed_origins` is explicit application configuration, not request headers.
    Requests without Origin remain available to non-browser clients. Session
    cookies must additionally be HttpOnly and SameSite=Lax at creation.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        max_body_bytes: int,
        allowed_origins: Sequence[str],
    ):
        if max_body_bytes <= 0:
            raise ValueError("max_body_bytes must be positive")
        self.app = app
        self.max_body_bytes = max_body_bytes
        self.allowed_origins = frozenset(allowed_origins)
        self._upload_slots = BoundedSemaphore(2)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        if scope["type"] != "http" or not (
            path == API_PREFIX or path.startswith(API_PREFIX + "/")
        ):
            await self.app(scope, receive, send)
            return
        identifier = uuid4().hex
        scope.setdefault("state", {})["request_id"] = identifier
        path = path.rstrip("/")
        is_recording = path.startswith(
            API_PREFIX + "/me/work-sessions/"
        ) and path.endswith("/recordings")
        if scope["method"] != "POST" or not (
            path == API_PREFIX + "/imports" or is_recording
        ):
            await self._bounded(scope, receive, send, identifier)
            return
        if not self._upload_slots.acquire(blocking=False):
            response = error_response(
                503,
                ErrorCode.SOURCE_UNAVAILABLE,
                "Импорт занят, повторите запрос",
                identifier,
            )
            await response(scope, receive, send)
            return
        try:
            await self._bounded(scope, receive, send, identifier)
        finally:
            self._upload_slots.release()

    async def _bounded(
        self, scope: Scope, receive: Receive, send: Send, identifier: str
    ) -> None:
        headers = {key.lower(): value for key, value in scope.get("headers", [])}

        async def reject(status: int, code: ErrorCode, message: str) -> None:
            response = error_response(status, code, message, identifier)
            await response(scope, receive, send)

        if scope["method"] not in {"GET", "HEAD", "OPTIONS"}:
            origin = headers.get(b"origin")
            if origin is not None and (
                origin.decode("latin-1") not in self.allowed_origins
            ):
                await reject(
                    403, ErrorCode.FORBIDDEN, "Запрос должен исходить от приложения"
                )
                return
        try:
            declared = int(headers.get(b"content-length", b"0"))
        except ValueError:
            await reject(400, ErrorCode.INVALID_CONTENT, "Некорректный размер запроса")
            return
        if declared < 0:
            await reject(400, ErrorCode.INVALID_CONTENT, "Некорректный размер запроса")
            return
        body_limit = (
            16 * 1024 if scope["path"] == API_PREFIX + "/login" else self.max_body_bytes
        )
        if declared > body_limit:
            await reject(
                413, ErrorCode.PAYLOAD_TOO_LARGE, "Превышен допустимый размер файла"
            )
            return

        # Buffer only up to the configured cap, before any controller changes
        # state. Enforce the cap even for chunked bodies or a false Content-Length.
        messages: list[Message] = []
        size = 0
        while True:
            message = await receive()
            messages.append(message)
            if message["type"] == "http.disconnect":
                return
            if message["type"] != "http.request":
                continue
            size += len(message.get("body", b""))
            if size > body_limit:
                await reject(
                    413, ErrorCode.PAYLOAD_TOO_LARGE, "Превышен допустимый размер файла"
                )
                return
            if not message.get("more_body", False):
                break
        iterator = iter(messages)

        async def bounded_receive() -> Message:
            try:
                return next(iterator)
            except StopIteration:
                return await receive()

        async def secured_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                existing = [
                    (key, value)
                    for key, value in message.get("headers", [])
                    if key.lower() not in {b"x-request-id", b"cache-control"}
                ]
                message["headers"] = existing + [
                    (b"x-request-id", identifier.encode("ascii")),
                    (b"cache-control", b"no-store"),
                    (b"x-content-type-options", b"nosniff"),
                ]
            await send(message)

        await self.app(scope, bounded_receive, secured_send)


class CursorPager:
    """Signed offsets are bound to the account, filters and collection by purpose."""

    def __init__(self, secret: bytes | None = None):
        self.secret = secrets.token_bytes(32) if secret is None else secret
        if len(self.secret) < 16:
            raise ValueError("cursor signing secret must have at least 16 bytes")

    def page(
        self,
        items: Sequence[T],
        *,
        purpose: str,
        cursor: str | None = None,
        limit: int = 50,
    ) -> Page[T]:
        try:
            PageQuery(cursor=cursor, limit=limit)
        except ValidationError as error:
            raise BoundaryError(
                400, ErrorCode.INVALID_FILTER, "Некорректная пагинация"
            ) from error
        offset = self._decode(cursor, purpose) if cursor else 0
        selected = list(items[offset : offset + limit])
        next_offset = offset + len(selected)
        return Page(
            items=selected,
            next_cursor=self._encode(next_offset, purpose)
            if next_offset < len(items)
            else None,
        )

    def _encode(self, offset: int, purpose: str) -> str:
        payload = json.dumps([offset, purpose], separators=(",", ":")).encode("utf-8")
        signature = hmac.digest(self.secret, payload, hashlib.sha256)
        return base64.urlsafe_b64encode(signature + payload).decode("ascii").rstrip("=")

    def _decode(self, cursor: str, purpose: str) -> int:
        try:
            if len(cursor) > 4096:
                raise ValueError("cursor too long")
            raw = base64.b64decode(
                cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True
            )
            signature, payload = raw[:32], raw[32:]
            expected = hmac.digest(self.secret, payload, hashlib.sha256)
            if not hmac.compare_digest(signature, expected):
                raise ValueError("invalid signature")
            offset, actual_purpose = json.loads(payload)
            if type(offset) is not int or offset < 0 or actual_purpose != purpose:
                raise ValueError("invalid purpose or offset")
            return offset
        except (ValueError, TypeError, UnicodeError) as error:
            raise BoundaryError(
                400, ErrorCode.INVALID_FILTER, "Недействительный курсор списка"
            ) from error
