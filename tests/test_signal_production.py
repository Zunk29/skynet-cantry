"""Production wiring with an isolated SQL database; no paid provider calls."""

import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from test_storage_workflow import TERMINATION_TEXT, termination_payload

from skynet_llm.db import Base, store_analysis
from skynet_llm.signal.app import create_app
from skynet_llm.signal.clock import FrozenClock
from skynet_llm.signal.domain import WorkSessionRecord
from skynet_llm.signal.production import ProductionData
from skynet_llm.signal.sql_repository import SQLRepository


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
                "SIGNAL_ADMIN_PASSWORD": "supervisor-password-test",
                "SIGNAL_MANAGER_PASSWORD": "manager-password-test",
            },
        )
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.client = self.connect()
        self.addCleanup(self.client.close)

    def connect(self):
        repo = SQLRepository(self.engine)
        # Transport construction does not send a request; the quality gate is tested below.
        app = create_app(data=ProductionData(repo), clock=self.clock, production=True)
        return TestClient(app)

    def login(self, account="supervisor", password="supervisor-password-test"):
        return self.client.post(
            "/api/v2/demo/session", json={"accountId": account, "password": password}
        )

    def test_password_sessions_restart_and_scope(self):
        self.assertEqual(self.login(password="wrong").status_code, 401)
        self.assertEqual(self.login().json()["source"], "production")
        token = self.client.cookies["signal_session"]
        with self.connect() as other:
            other.cookies.set("signal_session", token)
            self.assertEqual(other.get("/api/v2/me").json()["role"], "supervisor")
        self.client.post("/api/v2/logout")
        self.assertEqual(self.client.get("/api/v2/me").status_code, 401)
        self.assertEqual(
            self.login("manager-1", "manager-password-test").status_code, 200
        )
        self.assertEqual(self.client.get("/api/v2/locations").status_code, 403)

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
        from skynet_llm.signal.real_adapters import quarantined_analysis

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
