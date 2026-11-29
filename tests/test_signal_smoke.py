"""Test the real-HTTP smoke validator without pretending the app already exists."""

import unittest
from pathlib import Path

import httpx

from scripts.signal_smoke import ContractClient

CONTRACT = Path(__file__).resolve().parents[1] / "contracts" / "openapi.yaml"


class SmokeContractTests(unittest.TestCase):
    def client(self, status, payload):
        transport = httpx.MockTransport(
            lambda request: httpx.Response(status, json=payload, request=request)
        )
        client = httpx.Client(base_url="http://testserver", transport=transport)
        self.addCleanup(client.close)
        return ContractClient(client, CONTRACT)

    def test_valid_me(self):
        payload = {
            "accountId": "manager-1",
            "name": "Учебный менеджер",
            "role": "manager",
            "managerId": "1",
            "source": "demo",
        }
        api = self.client(200, payload)
        self.assertEqual(api.request("GET", "/me"), payload)
        self.assertEqual(api.checked, 1)

    def test_rejects_numeric_bigint_and_missing_nullable(self):
        for manager_id in [1, False]:
            with self.subTest(manager_id=manager_id):
                api = self.client(
                    200,
                    {
                        "accountId": "manager-1",
                        "name": "Учебный менеджер",
                        "role": "manager",
                        "managerId": manager_id,
                        "source": "demo",
                    },
                )
                with self.assertRaisesRegex(AssertionError, "schema mismatch"):
                    api.request("GET", "/me")
                self.assertEqual(api.checked, 0)

    def test_errors_resolve_component_responses(self):
        payload = {
            "error": {
                "code": "unauthenticated",
                "message": "Выберите учебную учётную запись",
                "requestId": "request-1",
            }
        }
        api = self.client(401, payload)
        self.assertEqual(api.request("GET", "/me", expected=401), payload)

    def test_error_diagnostics_never_include_private_response_body(self):
        api = self.client(500, {"token": "secret-not-for-console"})
        with self.assertRaises(AssertionError) as captured:
            api.request("GET", "/me")
        self.assertNotIn("secret-not-for-console", str(captured.exception))

    def test_path_parameters_keep_contract_lookup(self):
        api = self.client(
            404,
            {
                "error": {
                    "code": "not_found",
                    "message": "Объект не найден",
                    "requestId": "request-2",
                }
            },
        )
        response = api.request(
            "GET", "/dialogues/{id}/review", parameters={"id": "7"}, expected=404
        )
        self.assertEqual(response["error"]["code"], "not_found")

    def test_external_schema_references_are_not_fetched(self):
        api = self.client(200, {})
        with self.assertRaises(ValueError):
            api.resolve("https://untrusted.invalid/schema")
