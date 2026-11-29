"""Security, safe failures and scoped pagination before the HTTP app is wired."""

import asyncio
import json
import unittest

from fastapi import FastAPI, Query
from fastapi.testclient import TestClient
from starlette.exceptions import HTTPException

from skynet_llm.signal.http_support import (
    BoundaryError,
    CursorPager,
    RequestBoundary,
    install_error_handlers,
)


class HTTPBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.app = FastAPI()
        install_error_handlers(self.app)
        self.app.add_middleware(
            RequestBoundary,
            max_body_bytes=100,
            allowed_origins=["http://127.0.0.1:8787"],
        )
        self.calls = 0

        @self.app.post("/api/v2/change")
        def change():
            self.calls += 1
            return {"accepted": True}

        @self.app.get("/api/v2/filter")
        def query(limit: int = Query(ge=1)):
            return {"limit": limit}

        @self.app.get("/api/v2/missing")
        def missing():
            raise HTTPException(404, detail="private dialogue text")

        @self.app.get("/api/v2/failure")
        def failure():
            raise RuntimeError("token=not-for-log; private dialogue text")

        self.client = TestClient(self.app, raise_server_exceptions=False)
        self.addCleanup(self.client.close)

    def test_origin_rejected_before_mutation(self):
        for origin in ["https://evil.invalid", "null", "http://127.0.0.1:8787.evil"]:
            with self.subTest(origin=origin):
                response = self.client.post(
                    "/api/v2/change", headers={"Origin": origin}
                )
                self.assertEqual(response.status_code, 403)
                self.assertEqual(response.json()["error"]["code"], "forbidden")
        self.assertEqual(self.calls, 0)

    def test_allowed_origin_and_nonbrowser_client(self):
        for headers in [{}, {"Origin": "http://127.0.0.1:8787"}]:
            response = self.client.post("/api/v2/change", headers=headers)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        self.assertEqual(self.calls, 2)

    def test_oversize_and_invalid_length(self):
        response = self.client.post("/api/v2/change", content=b"x" * 101)
        self.assertEqual(response.status_code, 413)
        response = self.client.post("/api/v2/change", headers={"Content-Length": "-1"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.calls, 0)

    def test_chunked_size_limit_without_content_length(self):
        async def run():
            messages = iter(
                [
                    {"type": "http.request", "body": b"x" * 60, "more_body": True},
                    {"type": "http.request", "body": b"y" * 60, "more_body": False},
                ]
            )
            responses = []
            called = False

            async def receive():
                return next(messages)

            async def send(message):
                responses.append(message)

            async def app(scope, receive, send):
                nonlocal called
                called = True

            boundary = RequestBoundary(app, max_body_bytes=100, allowed_origins=[])
            await boundary(
                {
                    "type": "http",
                    "method": "POST",
                    "path": "/api/v2/imports",
                    "headers": [],
                },
                receive,
                send,
            )
            self.assertFalse(called)
            self.assertEqual(responses[0]["status"], 413)
            self.assertEqual(
                json.loads(responses[1]["body"])["error"]["code"], "payload_too_large"
            )

        asyncio.run(run())

    def test_errors_are_safe_and_request_ids_not_client_supplied(self):
        response = self.client.get(
            "/api/v2/missing", headers={"X-Request-ID": "attacker-controlled"}
        )
        self.assertEqual(response.status_code, 404)
        self.assertNotIn("private", response.text)
        identifier = response.json()["error"]["requestId"]
        self.assertEqual(response.headers["x-request-id"], identifier)
        self.assertNotEqual(identifier, "attacker-controlled")
        self.assertEqual(len(identifier), 32)

    def test_query_validation_uses_safe_400_envelope(self):
        response = self.client.get("/api/v2/filter?limit=private-invalid-input")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], "invalid_filter")
        self.assertNotIn("private-invalid-input", response.text)

    def test_unexpected_errors_redact_body_and_log(self):
        with self.assertLogs("skynet.signal.http", level="ERROR") as captured:
            response = self.client.get("/api/v2/failure")
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json()["error"]["code"], "internal_error")
        for text in [response.text, *captured.output]:
            self.assertNotIn("not-for-log", text)
            self.assertNotIn("private dialogue", text)


class CursorTests(unittest.TestCase):
    def setUp(self):
        self.pager = CursorPager(b"x" * 32)
        self.purpose = "manager-1:dialogues:session-1"

    def test_pages_and_empty_collection(self):
        first = self.pager.page(["1", "2", "3"], purpose=self.purpose, limit=2)
        self.assertEqual(first.items, ["1", "2"])
        second = self.pager.page(
            ["1", "2", "3"], purpose=self.purpose, limit=2, cursor=first.next_cursor
        )
        self.assertEqual(second.items, ["3"])
        self.assertIsNone(second.next_cursor)
        empty = self.pager.page([], purpose=self.purpose)
        self.assertEqual(empty.items, [])
        self.assertIsNone(empty.next_cursor)

    def test_cursor_bound_to_account_filters_and_collection(self):
        cursor = self.pager.page(["1", "2"], purpose=self.purpose, limit=1).next_cursor
        for purpose in ["manager-2:dialogues:session-1", self.purpose + ":new-filter"]:
            with self.subTest(purpose=purpose), self.assertRaises(BoundaryError):
                self.pager.page(["1", "2"], purpose=purpose, cursor=cursor)

    def test_bad_cursor_rejected_without_leaking_encoding_details(self):
        for cursor in ["bad", "!" * 20, "x" * 5000]:
            with (
                self.subTest(cursor=cursor[:10]),
                self.assertRaises(BoundaryError) as captured,
            ):
                self.pager.page([], purpose=self.purpose, cursor=cursor)
            self.assertEqual(captured.exception.status, 400)

    def test_invalid_limits(self):
        for limit in [0, -1, 101]:
            with self.subTest(limit=limit), self.assertRaises(BoundaryError):
                self.pager.page(["1"], purpose=self.purpose, limit=limit)
