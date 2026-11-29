"""Exercise the running demo over HTTP and validate responses against M01.

Run from the checkout: python scripts/signal_smoke.py --url http://127.0.0.1:8787
This script uses teaching accounts only and does not need a database or LLM key.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import httpx
import yaml
from jsonschema import Draft202012Validator, FormatChecker

ROOT = Path(__file__).resolve().parents[1]


class ContractClient:
    def __init__(self, client: httpx.Client, contract_path: Path):
        self.client = client
        self.contract = yaml.safe_load(contract_path.read_text(encoding="utf-8"))
        self.checked = 0

    def request(
        self, method: str, route: str, *, parameters=None, expected=200, **kwargs
    ):
        """Route is the contract template, not the interpolated request URL."""
        path = route
        for name, value in (parameters or {}).items():
            path = path.replace("{" + name + "}", str(value))
        response = self.client.request(method, "/api/v2" + path, **kwargs)
        if response.status_code != expected:
            # Do not print the body: a remote adapter could expose input data.
            raise AssertionError(
                f"{method} {route}: expected {expected}, got {response.status_code}"
            )
        operation = self.contract["paths"][route][method.lower()]
        definition = operation["responses"].get(str(expected))
        if definition is None:
            raise AssertionError(f"{method} {route}: undocumented HTTP {expected}")
        while "$ref" in definition:
            definition = self.resolve(definition["$ref"])
        schema = definition["content"]["application/json"]["schema"]
        validator = Draft202012Validator(
            {**self.contract, **schema}, format_checker=FormatChecker()
        )
        payload = response.json()
        errors = list(validator.iter_errors(payload))
        if errors:
            locations = ", ".join(
                ".".join(str(part) for part in error.absolute_path) or "<root>"
                for error in errors[:5]
            )
            raise AssertionError(f"{method} {route}: schema mismatch at {locations}")
        self.checked += 1
        return payload

    def resolve(self, reference: str):
        if not reference.startswith("#/"):
            raise ValueError("only local contract references are supported")
        value = self.contract
        for part in reference[2:].split("/"):
            value = value[part.replace("~1", "/").replace("~0", "~")]
        return value

    def sign_in(self, account_id: str):
        return self.request("POST", "/demo/session", json={"accountId": account_id})


def smoke(base_url: str) -> int:
    with httpx.Client(base_url=base_url.rstrip("/"), timeout=30) as transport:
        api = ContractClient(transport, ROOT / "contracts" / "openapi.yaml")
        api.request("GET", "/me", expected=401)
        accounts = api.request("GET", "/demo/accounts")["items"]
        supervisor = next(
            account for account in accounts if account["id"] == "supervisor"
        )
        api.sign_in(supervisor["id"])
        api.request("GET", "/me")
        api.request("GET", "/me/work", expected=403)
        locations = api.request("GET", "/locations")["items"]
        teams = api.request("GET", "/teams")["items"]
        sessions = api.request("GET", "/work-sessions")["items"]
        api.request("GET", "/assignments")
        api.request("GET", "/managers")
        api.request("GET", "/mobile-offices")
        if not locations or not sessions:
            raise AssertionError(
                "teaching fixtures must contain locations and sessions"
            )
        location_id = locations[0]["id"]
        api.request("GET", "/locations/{id}/dispatches", parameters={"id": location_id})
        api.request("GET", "/locations/{id}/overview", parameters={"id": location_id})
        if teams:
            api.request(
                "GET", "/teams/{id}/overview", parameters={"id": teams[0]["id"]}
            )
        current = next(session for session in sessions if session["managerId"] == "1")
        api.request("GET", "/managers/{id}/profile", parameters={"id": "1"})
        own_dialogues = api.request(
            "GET",
            "/work-sessions/{id}/dialogues",
            parameters={"id": current["id"]},
        )["items"]
        foreign = next(session for session in sessions if session["managerId"] != "1")
        foreign_dialogues = api.request(
            "GET",
            "/work-sessions/{id}/dialogues",
            parameters={"id": foreign["id"]},
        )["items"]
        manager = next(account for account in accounts if account["id"] == "manager-1")
        api.sign_in(manager["id"])
        api.request("GET", "/me")
        api.request("GET", "/me/work")
        api.request("GET", "/locations", expected=403)
        api.request(
            "GET",
            "/me/work-sessions/{id}/dialogues",
            parameters={"id": current["id"]},
        )
        api.request(
            "GET",
            "/me/work-sessions/{id}/dialogues",
            parameters={"id": foreign["id"]},
            expected=404,
        )
        if own_dialogues:
            api.request(
                "GET",
                "/dialogues/{id}/review",
                parameters={"id": own_dialogues[0]["id"]},
            )
        if foreign_dialogues:
            api.request(
                "GET",
                "/dialogues/{id}/review",
                parameters={"id": foreign_dialogues[0]["id"]},
                expected=404,
            )
        return api.checked


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8787")
    args = parser.parse_args()
    checked = smoke(args.url)
    print(f"PASS: {checked} HTTP responses satisfy the v2 contract and access smoke")


if __name__ == "__main__":
    main()
