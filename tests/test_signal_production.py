"""Production wiring with an isolated SQL database; no paid provider calls."""

import io
import tempfile
import unittest
import wave
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from test_storage_workflow import TERMINATION_TEXT, termination_payload

from skynet_llm.agent import parse_consultation
from skynet_llm.db import Base, store_analysis
from skynet_llm.signal.app import Settings, create_app
from skynet_llm.signal.clock import FrozenClock
from skynet_llm.signal.domain import ManagerRecord, WorkSessionRecord
from skynet_llm.signal.import_sources import TranscriptionResult
from skynet_llm.signal.production import ProductionData
from skynet_llm.signal.real_adapters import quarantined_analysis
from skynet_llm.signal.sql_repository import SignalState, SQLRepository


class ProductionTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.engine = create_engine(
            f"sqlite:///{Path(self.directory.name) / 'test.sqlite'}"
        )
        self.addCleanup(self.engine.dispose)
        Base.metadata.create_all(self.engine)
        self.clock = FrozenClock(datetime(2026, 11, 29, 12, tzinfo=UTC))
        self.environment = patch.dict(
            "os.environ",
            {
                "SIGNAL_ADMIN_LOGIN": "supervisor",
                "SIGNAL_ADMIN_PASSWORD": "supervisor-password-test",
                "SIGNAL_MANAGER_PASSWORD": "obsolete-shared-password",
                "SIGNAL_MICROPHONE_CONTROL": "0",
            },
        )
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.client = self.connect()
        self.addCleanup(self.client.close)

    def connect(self, **kwargs):
        repo = SQLRepository(self.engine)
        # Transport construction does not send a request; the quality gate is tested below.
        app = create_app(
            data=ProductionData(repo), clock=self.clock, production=True, **kwargs
        )
        return TestClient(app)

    def login(
        self, account="supervisor", password="supervisor-password-test", *, client=None
    ):
        return (client or self.client).post(
            "/api/v2/login", json={"login": account, "password": password}
        )

    def issue(self, manager_id="1"):
        result = self.client.post(f"/api/v2/runtime/managers/{manager_id}/password")
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.headers["Cache-Control"], "no-store")
        return result.json()

    def test_password_sessions_restart_and_scope(self):
        self.assertEqual(self.login(password="wrong").status_code, 401)
        self.assertEqual(self.login().json()["source"], "production")
        token = self.client.cookies["signal_session"]
        with self.connect() as other:
            other.cookies.set("signal_session", token)
            self.assertEqual(other.get("/api/v2/me").json()["role"], "supervisor")
        self.client.post("/api/v2/logout")
        self.assertEqual(self.client.get("/api/v2/me").status_code, 401)

    def test_issue_reset_and_deactivate_revoke_sessions_across_connections(self):
        self.assertEqual(self.client.get("/api/v2/demo/accounts").status_code, 404)
        self.assertEqual(
            self.client.post(
                "/api/v2/demo/session", json={"accountId": "manager-1"}
            ).status_code,
            404,
        )
        missing = self.login("does-not-exist", "invalid")
        unissued = self.login("manager-1", "obsolete-shared-password")
        self.assertEqual([missing.status_code, unissued.status_code], [401, 401])
        for key in ("message", "code"):
            self.assertEqual(
                missing.json()["error"][key], unissued.json()["error"][key]
            )
        self.assertEqual(self.login().status_code, 200)
        self.assertEqual(self.client.get("/api/v2/managers/1/profile").status_code, 200)
        first = self.issue()
        with self.connect() as manager:
            self.assertEqual(
                self.login(
                    first["login"], first["password"], client=manager
                ).status_code,
                200,
            )
            self.assertEqual(manager.get("/api/v2/locations").status_code, 403)
            self.assertEqual(
                manager.post("/api/v2/runtime/managers/1/password").status_code, 403
            )
            second = self.issue()
            self.assertNotEqual(first["password"], second["password"])
            self.assertEqual(manager.get("/api/v2/me").status_code, 401)
            self.assertEqual(
                self.login(
                    first["login"], first["password"], client=manager
                ).status_code,
                401,
            )
            self.assertEqual(
                self.login(
                    second["login"], second["password"], client=manager
                ).status_code,
                200,
            )
            disabled = self.client.post("/api/v2/runtime/managers/1/deactivate")
            self.assertEqual(disabled.status_code, 200, disabled.text)
            self.assertFalse(disabled.json()["isActive"])
            self.assertEqual(manager.get("/api/v2/me").status_code, 401)
            self.assertEqual(
                self.login(
                    second["login"], second["password"], client=manager
                ).status_code,
                401,
            )
        with Session(self.engine) as db:
            audit = db.scalars(
                select(SignalState).where(SignalState.key.like("credential-audit:%"))
            ).all()
            self.assertEqual(
                sorted(row.payload["action"] for row in audit),
                ["deactivated", "password_issued", "password_reset"],
            )
            self.assertTrue(
                all(
                    row.payload["actor"] == "supervisor"
                    and row.payload["manager_id"] == "1"
                    and row.payload["at"]
                    for row in audit
                )
            )
            stored = repr([row.payload for row in db.scalars(select(SignalState))])
            self.assertNotIn(first["password"], stored)
            self.assertNotIn(second["password"], stored)
        self.assertEqual(
            self.client.post("/api/v2/runtime/managers/1/password").status_code, 409
        )

    def test_rate_limit_persists_and_expires(self):
        for _ in range(5):
            self.assertEqual(self.login(password="wrong").status_code, 401)
        with self.connect() as other:
            denied = self.login(client=other)
            self.assertEqual(denied.status_code, 429)
            self.assertEqual(denied.json()["error"]["code"], "rate_limited")
            self.clock.advance(timedelta(minutes=15))
            self.assertEqual(self.login(client=other).status_code, 200)

    def test_runtime_session_writes_are_scoped(self):
        self.login()
        self.assertIsNone(
            self.client.get("/api/v2/runtime/context").json()["microphone"]
        )
        repo = self.client.app.state.services.data.repository
        foreign_manager = repo.insert(
            ManagerRecord(id="2", external_id="manager-other", name="Другой")
        )
        foreign = self.client.post(
            "/api/v2/runtime/session",
            json={
                "managerId": foreign_manager.id,
                "managerName": "Другой",
                "settlement": "Новая точка",
            },
        ).json()["id"]
        issued = self.issue()
        with self.connect() as manager:
            self.login(issued["login"], issued["password"], client=manager)
            body = {
                "managerId": "1",
                "managerName": "Менеджер",
                "settlement": "Новая точка",
            }
            for changes, status in [
                ({"managerId": "2"}, 404),
                ({"managerName": "Чужое имя"}, 403),
                ({"settlement": "Несуществующая точка"}, 403),
            ]:
                result = manager.post(
                    "/api/v2/runtime/session", json={**body, **changes}
                )
                self.assertEqual(result.status_code, status, result.text)
            self.assertEqual(
                manager.get(
                    f"/api/v2/me/work-sessions/{foreign}/dialogues"
                ).status_code,
                404,
            )
            self.assertEqual(
                manager.post(f"/api/v2/runtime/sessions/{foreign}/close").status_code,
                404,
            )
            own = manager.post("/api/v2/runtime/session", json=body)
            self.assertEqual(own.status_code, 200, own.text)
            self.assertEqual(
                manager.post(
                    f"/api/v2/runtime/sessions/{own.json()['id']}/close"
                ).status_code,
                200,
            )
        self.assertIsNone(repo.snapshot().work_sessions[foreign].ended_at)

    def test_live_orm_result_visible_in_review_and_primary_metrics(self):
        self.login()
        start = self.client.post(
            "/api/v2/runtime/session",
            json={
                "managerId": "1",
                "managerName": "Менеджер",
                "settlement": "Санкт-Петербург",
                "district": "Тестовый район",
            },
        )
        self.assertEqual(start.status_code, 200, start.text)
        work_id = start.json()["id"]
        repo = self.client.app.state.services.data.repository
        self.clock.advance(timedelta(seconds=5))
        with Session(self.engine) as session, session.begin():
            saved = store_analysis(
                session,
                termination_payload(),
                work_session_id=int(work_id),
                source_message_id="audio:test",
                occurred_at=self.clock.now(),
                transcript=TERMINATION_TEXT,
            )
            dialogue_id = str(saved.dialogue_id)
        review = self.client.get(f"/api/v2/dialogues/{dialogue_id}/review")
        self.assertEqual(review.status_code, 200, review.text)
        self.assertEqual(review.json()["outcome"], "contract_termination")
        self.assertEqual(
            review.json()["clientFeedback"]["answerQuote"],
            "Интернет постоянно пропадает.",
        )
        self.assertTrue(
            any(f["title"] == "Обрывы связи" for f in review.json()["findings"])
        )
        location = repo.snapshot().work_sessions[work_id].location_id
        overview = self.client.get(f"/api/v2/locations/{location}/overview").json()
        self.assertEqual(overview["source"], "production")
        self.assertEqual(overview["sales"]["terminationDialogues"]["value"], 1)
        self.assertIsNone(overview["sales"]["connected"]["value"])

    def test_unknown_roles_import_is_durable_and_never_calls_model(self):
        self.login()
        work = self.client.post(
            "/api/v2/runtime/session",
            json={
                "managerId": "1",
                "managerName": "Менеджер",
                "settlement": "Точка тестирования",
            },
        ).json()["id"]
        self.clock.advance(timedelta(seconds=2))
        self.client.app.state.services.imports.analysis_adapter.analyze = (
            lambda segment, **kwargs: quarantined_analysis(
                segment,
                visit_id=kwargs["visit_id"],
                shift_id=kwargs["shift_id"],
                reason="test-review-response",
            )
        )
        upload = self.client.post(
            "/api/v2/imports",
            headers={"Idempotency-Key": "quality-test"},
            data={
                "workSessionId": work,
                "sourceOccurredAt": self.clock.now().isoformat(),
            },
            files={
                "file": (
                    "visit.txt",
                    "НЕИЗВЕСТНО: Здравствуйте.\nНЕИЗВЕСТНО: Хочу подключить интернет.".encode(),
                    "text/plain",
                )
            },
        )
        self.assertEqual(upload.status_code, 202, upload.text)
        job_id = upload.json()["id"]
        with self.connect() as other:
            other.cookies.update(self.client.cookies)
            job = other.get(f"/api/v2/imports/{job_id}")
            self.assertEqual(job.status_code, 200, job.text)
            self.assertEqual(job.json()["status"], "completed")
            dialogue_id = job.json()["dialogues"][0]["dialogueId"]
            review = other.get(f"/api/v2/dialogues/{dialogue_id}/review").json()
            self.assertEqual(review["analysisStatus"], "needs_review")
            self.assertEqual(review["findings"], [])

    def test_zip_admission_limits_and_original_bytes_idempotency(self):
        self.login()
        created = self.client.post(
            "/api/v2/runtime/session",
            json={
                "managerId": "1",
                "managerName": "Менеджер",
                "settlement": "Точка SkyNet",
            },
        )
        self.assertEqual(created.status_code, 200, created.text)
        work = created.json()["id"]
        self.clock.advance(timedelta(seconds=2))
        stream = io.BytesIO()
        with wave.open(stream, "wb") as wav:
            wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            wav.writeframes(bytes(32000))
        packed = io.BytesIO()
        with zipfile.ZipFile(packed, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("visit.wav", stream.getvalue())
        zip_bytes = packed.getvalue()

        def upload(client, key, data=zip_bytes, mode="audio"):
            return client.post(
                "/api/v2/imports",
                headers={"Idempotency-Key": key},
                data={
                    "workSessionId": work,
                    "sourceOccurredAt": self.clock.now().isoformat(),
                    "archiveMode": mode,
                },
                files={"file": ("visit.zip", data, "application/zip")},
            )

        with self.connect(settings=Settings(max_upload_bytes=4096)) as small:
            small.cookies.update(self.client.cookies)
            self.assertEqual(upload(small, "file-limit", bytes(4097)).status_code, 413)
            self.assertEqual(upload(small, "body-limit", bytes(70000)).status_code, 413)
            with patch("skynet_llm.signal.archive.MAX_EXPANDED_BYTES", 500):
                self.assertEqual(upload(small, "expanded-limit").status_code, 413)

        service = self.client.app.state.services.imports
        entered, release = Event(), Event()
        call_count = 0

        def transcribe(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            entered.set()
            if not release.wait(10):
                raise TimeoutError()
            return TranscriptionResult(parse_consultation(TERMINATION_TEXT))

        service._transcriber.provider.transcribe = transcribe
        service.analysis_adapter.analyze = lambda segment, **kwargs: (
            quarantined_analysis(
                segment,
                visit_id=kwargs["visit_id"],
                shift_id=kwargs["shift_id"],
                reason="smoke",
            )
        )
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(upload, self.client, "original")
            try:
                self.assertTrue(entered.wait(10))
                self.assertEqual(upload(self.client, "parallel-new").status_code, 503)
                self.assertEqual(
                    upload(self.client, "original", mode="text").status_code, 409
                )
            finally:
                release.set()
            first = future.result(timeout=15)
        self.assertEqual(first.status_code, 202, first.text)
        self.assertEqual(
            upload(self.client, "original").json()["id"], first.json()["id"]
        )
        self.assertEqual(call_count, 1)
        with self.connect() as other:
            other.cookies.update(self.client.cookies)
            other.app.state.services.imports._transcriber.provider.transcribe = (
                transcribe
            )
            again = upload(other, "original")
            self.assertEqual(again.status_code, 202, again.text)
            self.assertEqual(again.json()["id"], first.json()["id"])
        self.assertEqual(call_count, 1)

    def test_sql_rollback_does_not_leave_half_session(self):
        repo = self.client.app.state.services.data.repository
        with self.assertRaises(RuntimeError), repo.atomic():
            repo.insert(
                WorkSessionRecord(
                    id=repo.next_id("work_sessions"),
                    manager_id="1",
                    location_id="1",
                    mobile_office_id="office-1",
                    started_at=self.clock.now(),
                )
            )
            raise RuntimeError("rollback")
        self.assertFalse(SQLRepository(self.engine).snapshot().work_sessions)


if __name__ == "__main__":
    unittest.main()
