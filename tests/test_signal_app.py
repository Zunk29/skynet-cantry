"""Actual HTTP/catalog integration; reports/import E2E is added when wired."""

import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from signal_test_data import create_access_test_data

from scripts.signal_smoke import ContractClient
from skynet_llm.signal.app import create_app
from skynet_llm.signal.catalog import SESSION_COOKIE

ROOT = Path(__file__).resolve().parents[1]


class SignalAppTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app(data=create_access_test_data())
        self.client = TestClient(self.app, raise_server_exceptions=False)
        self.addCleanup(self.client.close)
        self.api = ContractClient(self.client, ROOT / "contracts" / "openapi.yaml")

    def sign_in(self, account="supervisor"):
        return self.api.sign_in(account)

    def test_default_demo_allows_only_two_accounts(self):
        with TestClient(create_app()) as client:
            api = ContractClient(client, ROOT / "contracts" / "openapi.yaml")
            accounts = api.request("GET", "/demo/accounts")
            self.assertEqual(
                [(a["id"], a["role"]) for a in accounts["items"]],
                [("supervisor", "supervisor"), ("manager-1", "manager")],
            )
            self.assertIsNone(accounts["nextCursor"])
            for identifier in ("supervisor-limited", "manager-2"):
                with self.subTest(account=identifier):
                    api.request(
                        "POST",
                        "/demo/session",
                        json={"accountId": identifier},
                        expected=404,
                    )
            for account in accounts["items"]:
                api.sign_in(account["id"])
                self.assertEqual(api.request("GET", "/me")["accountId"], account["id"])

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

    def test_r1_filter_reproductions_no_longer_return_unfiltered_collections(self):
        self.sign_in()
        for route in ("/work-sessions", "/assignments"):
            result = self.api.request("GET", route, params={"managerId": "1"})
            self.assertTrue(result["items"])
            self.assertTrue(all(row["managerId"] == "1" for row in result["items"]))
            result = self.api.request(
                "GET",
                route,
                params={"from": "2099-01-01", "to": "2099-01-02"},
            )
            self.assertEqual(result["items"], [])
            self.assertIsNone(result["nextCursor"])
        for route, filters in (
            ("/work-sessions", {"assignmentId": "does-not-exist"}),
            ("/work-sessions", {"dispatchId": "does-not-exist"}),
            ("/assignments", {"dispatchId": "does-not-exist"}),
        ):
            result = self.api.request("GET", route, params=filters)
            self.assertEqual(result["items"], [])
            self.assertIsNone(result["nextCursor"])
        result = self.api.request(
            "GET",
            "/locations/{id}/dispatches",
            parameters={"id": "1"},
            params={"from": "2099-01-01", "to": "2099-01-02"},
        )
        self.assertEqual(result["items"], [])
        self.assertIsNone(result["nextCursor"])

    def test_date_and_id_validation_is_safe_400_for_all_filtered_routes(self):
        self.sign_in()
        routes = (
            ("/work-sessions", {}),
            ("/assignments", {}),
            ("/locations/{id}/dispatches", {"id": "1"}),
        )
        invalid_dates = (
            {"from": "secret-invalid"},
            {"from": "2026-11-29"},
            {"to": "2026-11-29"},
            {"from": "2026-11-29", "to": "2026-11-28"},
            {"from": "2026-02-30", "to": "2026-11-29"},
        )
        for route, path in routes:
            for filters in invalid_dates:
                with self.subTest(route=route, filters=filters):
                    result = self.api.request(
                        "GET", route, parameters=path, params=filters, expected=400
                    )
                    self.assertEqual(result["error"]["code"], "invalid_filter")
                    self.assertNotIn("secret", result["error"]["message"])
        for route in ("/work-sessions", "/assignments"):
            for filters in (
                {"managerId": "01"},
                {"managerId": "not-an-id"},
                {"dispatchId": ""},
            ):
                result = self.api.request("GET", route, params=filters, expected=400)
                self.assertEqual(result["error"]["code"], "invalid_filter")

    def test_combined_session_and_assignment_filters_intersect(self):
        self.sign_in()
        assignment = "dispatch-1-2026-11-29-manager-1"
        result = self.api.request(
            "GET",
            "/work-sessions",
            params={
                "locationId": "1",
                "managerId": "1",
                "assignmentId": assignment,
                "from": "2026-11-29",
                "to": "2026-11-29",
            },
        )
        self.assertEqual([row["id"] for row in result["items"]], ["101"])
        result = self.api.request(
            "GET",
            "/work-sessions",
            params={"managerId": "2", "assignmentId": assignment},
        )
        self.assertEqual(result["items"], [])
        result = self.api.request(
            "GET",
            "/assignments",
            params={"dispatchId": "dispatch-1-2026-11-29", "managerId": "1"},
        )
        self.assertEqual([row["id"] for row in result["items"]], [assignment])

    def test_filtered_pagination_only_counts_and_cursors_matching_subset(self):
        self.sign_in()
        for route, path, filters, expected_ids in (
            ("/work-sessions", {}, {"managerId": "1"}, {"91", "92", "101"}),
            (
                "/assignments",
                {},
                {"managerId": "1"},
                {
                    "dispatch-1-2026-11-29-manager-1",
                    "dispatch-1-2026-11-28-a-manager-1",
                    "dispatch-1-2026-11-28-b-manager-1",
                },
            ),
            (
                "/locations/{id}/dispatches",
                {"id": "1"},
                {"from": "2026-11-29", "to": "2026-11-29"},
                {"dispatch-1-2026-11-29", "dispatch-5-2026-11-29"},
            ),
        ):
            seen = []
            cursor = None
            for _ in range(len(expected_ids)):
                params = {**filters, "limit": "1"}
                if cursor is not None:
                    params["cursor"] = cursor
                page = self.api.request("GET", route, parameters=path, params=params)
                self.assertEqual(len(page["items"]), 1)
                seen.append(page["items"][0]["id"])
                cursor = page["nextCursor"]
            self.assertIsNone(cursor)
            self.assertEqual(set(seen), expected_ids)
            self.assertEqual(len(seen), len(set(seen)))
        single = self.api.request(
            "GET",
            "/work-sessions",
            params={"assignmentId": "dispatch-1-2026-11-29-manager-1", "limit": 1},
        )
        self.assertEqual(len(single["items"]), 1)
        self.assertIsNone(single["nextCursor"])

    def test_filters_and_pagination_never_expand_limited_supervisor_scope(self):
        self.sign_in("supervisor-limited")
        for route in ("/work-sessions", "/assignments"):
            result = self.api.request("GET", route, params={"managerId": "3"})
            self.assertEqual(result["items"], [])
            self.assertIsNone(result["nextCursor"])
        result = self.api.request(
            "GET", "/work-sessions", params={"managerId": "1", "limit": 1}
        )
        seen = []
        while True:
            self.assertEqual(result["items"][0]["locationId"], "1")
            seen.append(result["items"][0]["id"])
            if result["nextCursor"] is None:
                break
            result = self.api.request(
                "GET",
                "/work-sessions",
                params={"managerId": "1", "limit": 1, "cursor": result["nextCursor"]},
            )
        self.assertEqual(set(seen), {"91", "101"})
        self.api.request(
            "GET",
            "/locations/{id}/dispatches",
            parameters={"id": "2"},
            params={"from": "2099-01-01", "to": "2099-01-02"},
            expected=404,
        )

    def test_runtime_openapi_registers_every_static_query_filter(self):
        runtime = self.app.openapi()
        for route in ("/work-sessions", "/assignments", "/locations/{id}/dispatches"):
            static = self.api.contract["paths"][route]["get"]
            expected = {
                parameter["name"]
                for reference in static["parameters"]
                for parameter in [self.api.resolve(reference["$ref"])]
                if parameter["in"] == "query"
            }
            actual = {
                parameter["name"]
                for parameter in runtime["paths"]["/api/v2" + route]["get"][
                    "parameters"
                ]
                if parameter["in"] == "query"
            }
            self.assertEqual(actual, expected)
            parameters = runtime["paths"]["/api/v2" + route]["get"]["parameters"]
            for parameter in parameters:
                if parameter["name"] in {"from", "to"}:
                    variants = parameter["schema"].get("anyOf", [parameter["schema"]])
                    self.assertTrue(
                        any(
                            item.get("type") == "string"
                            and item.get("format") == "date"
                            for item in variants
                        )
                    )

    def test_dispatch_and_dates_intersect_before_paging_for_collections(self):
        self.sign_in()
        for route in ("/work-sessions", "/assignments"):
            filters = {
                "dispatchId": "dispatch-1-2026-11-29",
                "from": "2026-11-29",
                "to": "2026-11-29",
                "limit": 1,
            }
            first = self.api.request("GET", route, params=filters)
            self.assertEqual(len(first["items"]), 1)
            self.assertIsNotNone(first["nextCursor"])
            second = self.api.request(
                "GET", route, params={**filters, "cursor": first["nextCursor"]}
            )
            self.assertEqual(len(second["items"]), 1)
            self.assertIsNone(second["nextCursor"])
            rows = first["items"] + second["items"]
            self.assertEqual(len({r["id"] for r in rows}), 2)
            self.assertTrue(all(r["dispatchId"] == filters["dispatchId"] for r in rows))
            for changes in (
                {"from": "2026-11-28", "to": "2026-11-28"},
                {"dispatchId": "does-not-exist"},
            ):
                empty = self.api.request("GET", route, params={**filters, **changes})
                self.assertEqual(empty["items"], [])
                self.assertIsNone(empty["nextCursor"])
        self.sign_in("supervisor-limited")
        for route in ("/work-sessions", "/assignments"):
            empty = self.api.request(
                "GET",
                route,
                params={
                    "dispatchId": "dispatch-1-first",
                    "from": "2026-11-29",
                    "to": "2026-11-29",
                },
            )
            self.assertEqual(empty["items"], [])

    def test_query_dates_are_strict_canonical_calendar_dates_on_all_lists(self):
        self.sign_in()
        routes = (
            ("/work-sessions", {}),
            ("/assignments", {}),
            ("/locations/{id}/dispatches", {"id": "1"}),
        )
        invalid = (
            "0",
            "1795910400",
            "2026-11-29T00:00:00",
            "2026-11-29T00:00:00Z",
            "2026-11-29T00:00:00+03:00",
            " 2026-11-29",
            "2026-11-29 ",
            "2026-11-29\n",
            "20261129",
            "2026-1-1",
            "２０２６-１１-２９",
            "2026-02-29",
            "0000-01-01",
        )
        for route, path in routes:
            for value in invalid:
                for field in ("from", "to"):
                    filters = {"from": "2026-11-29", "to": "2026-11-29"}
                    filters[field] = value
                    with self.subTest(route=route, field=field, value=value):
                        error = self.api.request(
                            "GET",
                            route,
                            parameters=path,
                            params=filters,
                            expected=400,
                        )["error"]
                        self.assertEqual(error["code"], "invalid_filter")
                        self.assertTrue(error["requestId"])
                        self.assertNotIn(value, error["message"])
            # Valid canonical leap day is accepted, even with no matching data.
            result = self.api.request(
                "GET",
                route,
                parameters=path,
                params={"from": "2024-02-29", "to": "2024-02-29"},
            )
            self.assertEqual(result["items"], [])
            current = self.api.request(
                "GET",
                route,
                parameters=path,
                params={"from": "2026-11-29", "to": "2026-11-29"},
            )
            self.assertTrue(current["items"])
