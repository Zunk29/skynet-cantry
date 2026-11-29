"""Real loopback HTTP, in-memory services, and the checked-in v2 contract."""

import json
import socket
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path

import httpx
import uvicorn
from signal_test_data import create_access_test_data

from scripts.signal_smoke import ContractClient, smoke
from skynet_llm.signal import dto
from skynet_llm.signal.app import create_app
from skynet_llm.signal.bootstrap import seed_demo_analyses
from skynet_llm.signal.domain import WorkSessionRecord
from skynet_llm.signal.fixtures import (
    CURRENT_DISPATCH_ID,
    bundled_red_dialogue,
    create_demo_data,
)
from skynet_llm.signal.ports import Source

ROOT = Path(__file__).resolve().parents[1]


class SignalPipelineTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app(data=create_access_test_data())
        self.services = self.app.state.services
        seed_demo_analyses(self.services)
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        self.addCleanup(listener.close)
        self.url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        self.server = uvicorn.Server(
            uvicorn.Config(self.app, log_level="critical", access_log=False)
        )
        self.thread = threading.Thread(
            target=self.server.run, kwargs={"sockets": [listener]}, daemon=True
        )
        self.thread.start()
        self.addCleanup(self.stop_server)
        deadline = time.monotonic() + 10
        while not self.server.started and self.thread.is_alive():
            if time.monotonic() > deadline:
                self.fail("HTTP server did not start")
            threading.Event().wait(0.01)
        self.client = httpx.Client(base_url=self.url, timeout=10)
        self.addCleanup(self.client.close)
        self.api = ContractClient(self.client, ROOT / "contracts/openapi.yaml")
        self.api.sign_in("supervisor")

    def stop_server(self):
        self.server.should_exit = True
        self.thread.join(timeout=10)
        self.assertFalse(self.thread.is_alive(), "HTTP server leaked")

    def upload(self, key="pipeline", source="pipeline", *, malformed=False, api=None):
        transcript, _ = bundled_red_dialogue()
        visits = [
            {
                "segmentKey": str(index),
                "occurredAt": f"2026-11-29T09:{30 + index}:00Z",
                "transcript": transcript,
                "clientType": "new",
                "sourceCoverage": "complete",
            }
            for index in range(2)
        ]
        if malformed:
            visits.append({"segmentKey": "bad", "occurredAt": "not-a-date"})
        return (api or self.api).request(
            "POST",
            "/imports",
            expected=202,
            headers={"Idempotency-Key": key},
            data={"workSessionId": "101"},
            files={
                "file": (
                    "visits.json",
                    json.dumps({"sourceId": source, "visits": visits}),
                    "application/json",
                )
            },
        )

    def settled(self, identifier):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            job = self.api.request(
                "GET", "/imports/{id}", parameters={"id": identifier}
            )
            if job["status"] not in {"queued", "processing"}:
                return job
            threading.Event().wait(0.01)
        self.fail("Import never settled")

    def test_every_static_route_is_registered_and_served(self):
        runtime = self.app.openapi()["paths"]
        for route, operations in self.api.contract["paths"].items():
            for method, operation in operations.items():
                if method not in {"get", "post"}:
                    continue
                self.assertEqual(
                    runtime["/api/v2" + route][method]["operationId"],
                    operation["operationId"],
                )
        for path, identifier in [
            ("/locations/{id}/overview", "1"),
            ("/teams/{id}/overview", "team-1"),
            ("/managers/{id}/profile", "1"),
            ("/locations/{id}/losses/evidence", "1"),
            ("/teams/{id}/losses/evidence", "team-1"),
        ]:
            with self.subTest(path=path):
                self.api.request("GET", path, parameters={"id": identifier})
        self.api.request(
            "POST",
            "/work-sessions",
            json={"assignmentId": CURRENT_DISPATCH_ID + "-manager-1"},
        )
        job = self.settled(self.upload()["id"])
        self.assertEqual(job["status"], "completed")
        self.api.request(
            "POST", "/imports/{id}/retry", parameters={"id": job["id"]}, expected=409
        )
        self.api.request("POST", "/work-sessions/{id}/close", parameters={"id": "101"})
        summary = self.api.request(
            "POST",
            "/managers/{id}/daily-summaries/{date}/finalize",
            parameters={"id": "1", "date": "2026-11-29"},
            expected=202,
        )
        self.assertEqual(summary["status"], "completed")
        weekly = self.api.request(
            "POST",
            "/locations/{id}/weekly-summaries/{weekStart}/finalize",
            parameters={"id": "1", "weekStart": "2026-11-16"},
            expected=202,
        )
        self.assertEqual(weekly["status"], "completed")
        self.assertGreater(smoke(self.url), 20)

    def test_overview_filters_paging_and_safe_errors(self):
        overview = self.api.request(
            "GET",
            "/locations/{id}/overview",
            parameters={"id": "1"},
            params={"dispatchId": CURRENT_DISPATCH_ID},
        )
        self.assertEqual(
            [
                overview["sales"][key]["value"]
                for key in ("newVisits", "applications", "connected")
            ],
            [20, 3, 2],
        )
        first = self.api.request(
            "GET",
            "/locations/{id}/losses/evidence",
            parameters={"id": "1"},
            params={"dispatchId": CURRENT_DISPATCH_ID, "limit": 1},
        )
        self.assertTrue(first["items"])
        self.assertIsNotNone(first["nextCursor"])
        second = self.api.request(
            "GET",
            "/locations/{id}/losses/evidence",
            parameters={"id": "1"},
            params={
                "dispatchId": CURRENT_DISPATCH_ID,
                "limit": 1,
                "cursor": first["nextCursor"],
            },
        )
        self.assertNotEqual(first["items"], second["items"])
        for filters in [
            {"from": "2026-11-29"},
            {"from": "0", "to": "2026-11-29"},
            {"from": "2026-11-30", "to": "2026-11-29"},
            {
                "dispatchId": CURRENT_DISPATCH_ID,
                "from": "2026-11-29",
                "to": "2026-11-29",
            },
            {"asOf": "2026-11-29T12:00:00+03:00"},
        ]:
            self.api.request(
                "GET",
                "/locations/{id}/overview",
                parameters={"id": "1"},
                params=filters,
                expected=400,
            )
        for field in ("activations", "applications", "disconnections"):
            original = self.services.data.sources
            self.services.reports.sources = replace(
                original, **{field: Source(available=False)}
            )
            unavailable = self.api.request(
                "GET",
                "/locations/{id}/overview",
                parameters={"id": "1"},
                params={"dispatchId": CURRENT_DISPATCH_ID},
            )
            metric = {
                "activations": unavailable["sales"]["connected"],
                "applications": unavailable["sales"]["applications"],
                "disconnections": unavailable["losses"]["disconnected"],
            }[field]
            self.assertIsNone(metric["value"])
            self.assertEqual(metric["coverage"], "unavailable")
            self.services.reports.sources = original

    def test_import_repeat_concurrent_partial_retry_and_full_quotes(self):
        first = self.upload()
        completed = self.settled(first["id"])
        self.assertEqual(completed["status"], "completed")
        self.assertEqual(completed["completedSegments"], 2)
        self.assertEqual(len(completed["dialogues"]), 2)
        self.assertEqual(self.upload()["id"], first["id"])
        token = self.client.cookies.get("signal_session")

        def repeat():
            with httpx.Client(
                base_url=self.url, cookies={"signal_session": token}
            ) as client:
                return self.upload(
                    api=ContractClient(client, ROOT / "contracts/openapi.yaml")
                )["id"]

        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=2) as workers:
            self.assertEqual(
                list(workers.map(lambda _: repeat(), range(2))), [first["id"]] * 2
            )
        partial = self.settled(self.upload("partial", "partial", malformed=True)["id"])
        self.assertEqual(partial["status"], "partial")
        self.assertTrue(partial["errors"])
        self.api.request(
            "POST",
            "/imports/{id}/retry",
            parameters={"id": partial["id"]},
            expected=409,
        )
        original = self.services.imports.analysis_adapter

        class OnceUnavailable:
            failed = False

            def analyze(self, *args, **kwargs):
                if not self.failed:
                    self.failed = True
                    raise RuntimeError("private provider diagnostic")
                return original.analyze(*args, **kwargs)

        self.services.imports.analysis_adapter = OnceUnavailable()
        retryable = self.settled(self.upload("retry", "retry")["id"])
        self.assertEqual(retryable["status"], "partial")
        self.assertNotIn("private provider diagnostic", json.dumps(retryable))
        self.services.imports.analysis_adapter = original
        retry = self.api.request(
            "POST",
            "/imports/{id}/retry",
            parameters={"id": retryable["id"]},
            expected=202,
        )
        self.assertEqual(self.settled(retry["id"])["status"], "completed")
        dialogues = self.api.request(
            "GET", "/work-sessions/{id}/dialogues", parameters={"id": "101"}
        )["items"]
        latest = dialogues[0]
        self.assertEqual(latest["clientType"], "new")
        self.assertEqual(latest["analysisStatus"], "completed")
        review = self.api.request(
            "GET", "/dialogues/{id}/review", parameters={"id": latest["id"]}
        )
        self.assertTrue(review["findings"])
        replies = {r["id"]: r["text"] for r in review["replies"]}
        for finding in review["findings"]:
            for quote in finding["evidence"]:
                self.assertEqual(quote["text"], replies[quote["replyId"]])

    def test_day_publication_role_scope_and_manager_feedback(self):
        route = "/managers/{id}/daily-summaries/{date}/finalize"
        params = {"id": "1", "date": "2026-11-29"}
        self.api.request("POST", route, parameters=params, expected=409)
        imported = self.upload()
        self.settled(imported["id"])
        current = self.services.data.repository.snapshot().work_sessions["101"]
        self.services.data.repository.insert(
            WorkSessionRecord(
                id="999",
                manager_id="1",
                location_id="1",
                mobile_office_id="office-1",
                started_at=current.started_at,
            )
        )
        self.api.sign_in("manager-1")
        context = self.api.request("GET", "/me/work")
        self.assertEqual(context["lastPublishedDailySummary"]["workDate"], "2026-11-28")
        self.assertIsNone(context["currentDailySummaryStatus"])
        for path in ["/locations/{id}/overview", "/managers/{id}/profile"]:
            self.api.request("GET", path, parameters={"id": "1"}, expected=403)
        self.api.request("POST", route, parameters=params, expected=403)
        self.api.request(
            "POST",
            "/imports",
            expected=403,
            headers={"Idempotency-Key": "forbidden"},
            data={"workSessionId": "101"},
            files={"file": ("a.txt", b"private text")},
        )
        self.api.sign_in("supervisor-limited")
        self.api.request(
            "GET", "/managers/{id}/profile", parameters={"id": "4"}, expected=404
        )
        self.api.sign_in("supervisor")
        self.api.request("POST", "/work-sessions/{id}/close", parameters={"id": "101"})
        self.api.request("POST", route, parameters=params, expected=409)
        self.assertEqual(self.upload()["id"], imported["id"])
        profile = self.api.request(
            "GET", "/managers/{id}/profile", parameters={"id": "1"}
        )
        self.assertEqual(profile["latestDailySummary"]["workDate"], "2026-11-28")
        self.api.request("POST", "/work-sessions/{id}/close", parameters={"id": "999"})
        first = self.api.request("POST", route, parameters=params, expected=202)
        self.assertEqual(
            first, self.api.request("POST", route, parameters=params, expected=202)
        )
        self.api.sign_in("manager-1")
        context = self.api.request("GET", "/me/work")
        self.assertEqual(context["lastPublishedDailySummary"]["id"], first["id"])
        self.assertEqual(context["currentDailySummaryStatus"], "completed")

    def test_strict_finalize_dates_and_safe_upload_errors(self):
        for raw in ["0", "2026-1-01", "2026-02-30", "2026-11-29T00:00:00Z"]:
            self.api.request(
                "POST",
                "/managers/{id}/daily-summaries/{date}/finalize",
                parameters={"id": "1", "date": raw},
                expected=400,
            )
        self.api.request(
            "POST",
            "/locations/{id}/weekly-summaries/{weekStart}/finalize",
            parameters={"id": "1", "weekStart": "2026-11-23"},
            expected=409,
        )
        self.api.request(
            "POST",
            "/locations/{id}/weekly-summaries/{weekStart}/finalize",
            parameters={"id": "1", "weekStart": "2026-11-17"},
            expected=400,
        )
        result = self.api.request(
            "POST",
            "/imports",
            expected=415,
            headers={"Idempotency-Key": "bad-type"},
            data={"workSessionId": "101"},
            files={"file": ("secret.exe", b"\x00\xffsecret bytes")},
        )
        self.assertNotIn("secret", json.dumps(result))

    def test_explicit_data_never_gets_seeded_and_unknown_not_completed(self):
        data = create_demo_data()
        app = create_app(data=data, seed_demo=True)
        self.addCleanup(app.state.services.imports.close)
        self.assertFalse(data.repository.snapshot().dialogue_analyses)
        snapshot = self.services.data.repository.snapshot()
        states = {a.dialogue_id: a.status for a in snapshot.dialogue_analyses.values()}
        self.assertEqual(states["1"], dto.StoredAnalysisStatus.NEEDS_REVIEW)
        self.assertEqual(states["4"], dto.StoredAnalysisStatus.COMPLETED)


if __name__ == "__main__":
    unittest.main()
