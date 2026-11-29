"""Actual HTTP/catalog integration; reports/import E2E is added when wired."""

import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from scripts.signal_smoke import ContractClient
from skynet_llm.signal.app import create_app
from skynet_llm.signal.catalog import SESSION_COOKIE

ROOT = Path(__file__).resolve().parents[1]


class SignalAppTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.client = TestClient(self.app, raise_server_exceptions=False)
        self.addCleanup(self.client.close)
        self.api = ContractClient(self.client, ROOT / "contracts" / "openapi.yaml")

    def sign_in(self, account="supervisor"):
        return self.api.sign_in(account)

    def test_auth_cookie_is_server_generated_http_only_and_role_not_in_request(self):
        self.api.request("GET", "/me", expected=401)
        response = self.client.post(
            "/api/v2/demo/session", json={"accountId": "manager-1"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["role"], "manager")
        cookie = response.headers["set-cookie"].lower()
        self.assertIn("httponly", cookie)
        self.assertIn("samesite=lax", cookie)
        self.assertIn("path=/", cookie)
        token = self.client.cookies[SESSION_COOKIE]
        self.assertNotEqual(token, "manager-1")
        self.assertNotIn(token, response.text)
        self.api.request("GET", "/me")
        response = self.client.post(
            "/api/v2/demo/session",
            json={"accountId": "manager-1", "role": "supervisor", "managerId": "2"},
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.api.request("GET", "/me")["managerId"], "1")

    def test_switching_account_revokes_previous_cookie(self):
        self.sign_in("manager-1")
        old_cookie = self.client.cookies[SESSION_COOKIE]
        self.sign_in("supervisor")
        self.assertEqual(self.api.request("GET", "/me")["role"], "supervisor")
        with TestClient(self.app, raise_server_exceptions=False) as second:
            second.cookies.set(SESSION_COOKIE, old_cookie)
            self.assertEqual(second.get("/api/v2/me").status_code, 401)

    def test_catalogues_validate_against_contract(self):
        self.sign_in()
        for path in [
            "/demo/accounts",
            "/locations",
            "/teams",
            "/managers",
            "/mobile-offices",
            "/assignments",
            "/work-sessions",
        ]:
            with self.subTest(path=path):
                self.api.request("GET", path)
        self.api.request("GET", "/locations/{id}/dispatches", parameters={"id": "1"})

    def test_manager_cannot_use_supervisor_collections_or_mutations(self):
        self.sign_in("manager-1")
        for path in ["/locations", "/teams", "/assignments", "/work-sessions"]:
            with self.subTest(path=path):
                self.api.request("GET", path, expected=403)
        self.api.request(
            "POST",
            "/work-sessions",
            json={"assignmentId": "dispatch-1-2026-11-29-manager-1"},
            expected=403,
        )
        self.api.request(
            "POST", "/work-sessions/{id}/close", parameters={"id": "101"}, expected=403
        )

    def test_dialogues_scoped_and_raw_text_does_not_invent_analysis(self):
        self.sign_in("manager-1")
        own = self.api.request(
            "GET", "/me/work-sessions/{id}/dialogues", parameters={"id": "101"}
        )
        self.assertTrue(own["items"])
        review = self.api.request(
            "GET", "/dialogues/{id}/review", parameters={"id": own["items"][0]["id"]}
        )
        self.assertTrue(review["replies"])
        self.assertEqual(review["analysisStatus"], "not_analyzed")
        self.assertIsNone(review["checklist"])
        self.api.request(
            "GET",
            "/me/work-sessions/{id}/dialogues",
            parameters={"id": "102"},
            expected=404,
        )
        snapshot = self.app.state.services.data.repository.snapshot()
        foreign = next(
            row for row in snapshot.dialogues.values() if row.work_session_id == "102"
        )
        for identifier in [foreign.id, "999999"]:
            self.api.request(
                "GET",
                "/dialogues/{id}/review",
                parameters={"id": identifier},
                expected=404,
            )

    def test_pagination_is_scoped_and_query_limits_are_400(self):
        self.sign_in()
        first = self.api.request("GET", "/work-sessions", params={"limit": 1})
        second = self.api.request(
            "GET",
            "/work-sessions",
            params={"limit": 1, "cursor": first["nextCursor"]},
        )
        self.assertNotEqual(first["items"][0]["id"], second["items"][0]["id"])
        self.sign_in("supervisor-limited")
        response = self.client.get(
            "/api/v2/work-sessions", params={"cursor": first["nextCursor"]}
        )
        self.assertEqual(response.status_code, 400)
        for limit in ["0", "101", "secret"]:
            response = self.client.get("/api/v2/work-sessions", params={"limit": limit})
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json()["error"]["code"], "invalid_filter")

    def test_open_close_idempotence_over_http(self):
        self.sign_in()
        body = {"assignmentId": "dispatch-1-2026-11-29-manager-1"}
        first = self.api.request("POST", "/work-sessions", json=body)
        second = self.api.request("POST", "/work-sessions", json=body)
        self.assertEqual(first["id"], second["id"])
        one = self.api.request(
            "POST", "/work-sessions/{id}/close", parameters={"id": first["id"]}
        )
        two = self.api.request(
            "POST", "/work-sessions/{id}/close", parameters={"id": first["id"]}
        )
        self.assertEqual(one, two)
        self.assertIsNotNone(one["endedAt"])

    def test_unknown_api_and_foreign_origin_are_safe(self):
        response = self.client.get("/api/v2/not-real")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["code"], "not_found")
        response = self.client.post(
            "/api/v2/demo/session",
            json={"accountId": "supervisor"},
            headers={"Origin": "https://foreign.invalid"},
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(self.client.cookies.get(SESSION_COOKIE))
