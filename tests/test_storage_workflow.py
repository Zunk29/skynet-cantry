"""Exercise v5 extraction contracts and transactional SQLAlchemy persistence offline."""

import copy
import unittest
from datetime import UTC, datetime, timedelta, timezone

import test_integration as fixtures
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateTable
from test_integration import (
    ScriptedTransport,
    checklist_review,
    consultation_review,
    routing,
)

from skynet_llm.db import (
    Base,
    Dialogue,
    DialogueAnalysis,
    Finding,
    Location,
    Manager,
    Summary,
    SummarySource,
    WorkSession,
    store_analysis,
    store_summary,
)
from skynet_llm.presentation import TxtAnalysis

TERMINATION_TEXT = (
    "Менеджер: Здравствуйте.\n"
    "Клиент: Хочу расторгнуть договор из-за постоянных обрывов.\n"
    "Менеджер: Для улучшения сервиса объясните, почему услуга не подходит?\n"
    "Клиент: Интернет постоянно пропадает.\n"
)


def termination_review():
    review = consultation_review()
    review["client_feedback"] = {
        "question_ids": ["R003"],
        "answer_ids": ["R004"],
        "answer_quote": "Интернет постоянно пропадает.",
    }
    review["client_problems"] = [
        {
            "topic": "Обрывы связи",
            "description": "Клиент сообщает о регулярных обрывах",
            "visitor_ids": ["R002", "R004"],
        }
    ]
    review["decision_reason"] = {
        "relation": "termination",
        "claim": "Расторжение из-за обрывов",
        "visitor_ids": ["R002"],
        "decision_quote": "Хочу расторгнуть договор из-за постоянных обрывов.",
    }
    return review


def termination_payload(review=None):
    decision = routing("contract_termination", ["R002"], termination_state="requested")
    return fixtures.IntegrationTests().analyze(
        ScriptedTransport(decision, review or termination_review()),
        TERMINATION_TEXT,
        category="red",
    )


class WorkflowTests(unittest.TestCase):
    def test_green_extracts_only_checklist_and_model_count(self):
        transport = ScriptedTransport(
            routing("submitted", ["R003"], application_reference="DEMO-1"),
            checklist_review(),
        )
        result = fixtures.IntegrationTests().analyze(transport, category="green")
        self.assertEqual(result["result"]["schema_version"], "skynet.visit-result.v5")
        self.assertEqual(result["checklist_completed_count"], 10)
        self.assertIsNone(result["result"]["review"])
        self.assertEqual(len(transport.calls), 2)
        self.assertEqual(result["result"]["status"], "reviewed")

    def test_count_mismatch_is_retried_not_silently_recalculated(self):
        invalid = {**checklist_review(), "checklist_completed_count": 9}
        model = ScriptedTransport(
            routing("submitted", ["R003"], application_reference=None),
            invalid,
            checklist_review(),
        )
        result = fixtures.IntegrationTests().analyze(model)
        self.assertEqual(result["checklist_completed_count"], 10)
        self.assertEqual(len(model.calls), 3)
        self.assertIn("must equal", result["audit"]["checklist"]["earlier_errors"][0])

    def test_failed_green_checklist_keeps_unknown_count(self):
        from skynet_llm.transport import ModelTransportError

        model = ScriptedTransport(
            routing("submitted", ["R003"], application_reference=None),
            ModelTransportError("offline"),
            ModelTransportError("offline"),
        )
        result = fixtures.IntegrationTests().analyze(model)
        self.assertEqual(result["result"]["status"], "needs_review")
        self.assertIsNone(result["checklist_completed_count"])

    def test_termination_and_feedback_have_separate_evidence(self):
        result = termination_payload()
        self.assertEqual(
            result["visit_facts"]["contract_termination_state"], "requested"
        )
        self.assertEqual(
            result["result"]["review"]["decision_reason"]["relation"], "termination"
        )
        self.assertEqual(
            result["result"]["review"]["client_feedback"]["answer_ids"], ["R004"]
        )

    def test_bad_feedback_quote_and_question_roles_are_rejected(self):
        for mutation in ("quote", "speaker", "unanswered"):
            with self.subTest(mutation=mutation):
                good = termination_review()
                bad = copy.deepcopy(good)
                if mutation == "quote":
                    bad["client_feedback"]["answer_quote"] = "Придуманная цитата"
                elif mutation == "speaker":
                    bad["questions"] = [
                        {
                            "topic": "Test",
                            "question_ids": ["R001"],
                            "answer_ids": ["R002"],
                            "status": "answered",
                        }
                    ]
                else:
                    bad["questions"] = [
                        {
                            "topic": "Test",
                            "question_ids": ["R002"],
                            "answer_ids": ["R003"],
                            "status": "unanswered",
                        }
                    ]
                model = ScriptedTransport(
                    routing(
                        "contract_termination", ["R002"], termination_state="requested"
                    ),
                    bad,
                    good,
                )
                result = fixtures.IntegrationTests().analyze(model, TERMINATION_TEXT)
                self.assertEqual(len(model.calls), 3)
                self.assertEqual(result["result"]["status"], "reviewed")

    def test_feedback_question_without_answer_is_not_invented(self):
        review = termination_review()
        review["client_feedback"] = {
            "question_ids": ["R003"],
            "answer_ids": [],
            "answer_quote": None,
        }
        self.assertIsNone(
            termination_payload(review)["result"]["review"]["client_feedback"][
                "answer_quote"
            ]
        )

    def test_source_category_is_not_overwritten_on_conflict(self):
        model = ScriptedTransport(
            routing("submitted", ["R003"], application_reference=None),
            routing("unclear", ["R003"], reason="conflicting"),
        )
        result = fixtures.IntegrationTests().analyze(model, category="red")
        self.assertEqual(result["category"], "red")
        self.assertEqual(result["result"]["status"], "needs_review")
        self.assertIsNone(result["checklist_completed_count"])


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)

        @event.listens_for(self.engine, "connect")
        def foreign_keys(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")

        Base.metadata.create_all(self.engine)
        self.when = datetime(2026, 11, 29, 9, tzinfo=UTC)
        with Session(self.engine) as session, session.begin():
            manager = Manager(name="Demo")
            location = Location(settlement="Demo", district="District")
            session.add_all([manager, location])
            session.flush()
            work = WorkSession(
                manager_id=manager.id,
                location_id=location.id,
                mobile_office_id="office-1",
                started_at=self.when - timedelta(hours=1),
            )
            session.add(work)
            session.flush()
            self.work_id, self.manager_id, self.location_id = (
                work.id,
                manager.id,
                location.id,
            )

    def save(self, session, payload=None, **kwargs):
        return store_analysis(
            session,
            payload or termination_payload(),
            work_session_id=self.work_id,
            source_message_id="source:1",
            occurred_at=self.when,
            transcript=TERMINATION_TEXT,
            **kwargs,
        )

    def test_atomic_roundtrip_feedback_problems_and_idempotency(self):
        payload = termination_payload()
        with Session(self.engine) as session, session.begin():
            result = self.save(session, payload)
            repeated = self.save(session, payload)
            self.assertEqual(result.id, repeated.id)
        with Session(self.engine) as session:
            analysis = session.scalar(select(DialogueAnalysis))
            self.assertEqual(analysis.checklist_completed_count, 0)
            self.assertEqual(
                analysis.client_feedback["answer_quote"],
                "Интернет постоянно пропадает.",
            )
            self.assertEqual(TxtAnalysis.from_payload(analysis.report).category, "red")
            problems = session.scalars(
                select(Finding).where(Finding.kind == "client_problem")
            ).all()
            self.assertEqual(len(problems), 1)
            self.assertEqual(problems[0].evidence_basis, "explicit_feedback")
            self.assertEqual(len(problems[0].evidence_quotes), 2)
            self.assertEqual(
                session.scalar(select(func.count()).select_from(Dialogue)), 1
            )

    def test_green_does_not_store_errors_or_customer_problems(self):
        from test_integration import VISIT

        payload = fixtures.IntegrationTests().analyze(
            ScriptedTransport(
                routing("submitted", ["R003"], application_reference=None),
                checklist_review(),
            ),
            category="green",
        )
        with Session(self.engine) as session, session.begin():
            store_analysis(
                session,
                payload,
                work_session_id=self.work_id,
                source_message_id="green:1",
                occurred_at=self.when,
                transcript=VISIT,
            )
        with Session(self.engine) as session:
            self.assertEqual(
                session.scalar(select(func.count()).select_from(Finding)), 0
            )
            self.assertEqual(
                session.scalar(select(DialogueAnalysis)).checklist_completed_count, 10
            )

    def test_conflicting_retry_and_wrong_metadata_do_not_overwrite(self):
        payload = termination_payload()
        with Session(self.engine) as session, session.begin():
            self.save(session, payload)
        with (
            Session(self.engine) as session,
            session.begin(),
            self.assertRaisesRegex(ValueError, "different data"),
        ):
            self.save(session, payload, external_client_id="changed")
        with Session(self.engine) as session:
            self.assertIsNone(session.scalar(select(Dialogue)).external_client_id)

    def test_outer_transaction_rolls_back_entire_visit(self):
        with (
            Session(self.engine) as session,
            self.assertRaises(RuntimeError),
            session.begin(),
        ):
            self.save(session)
            raise RuntimeError("abort")
        with Session(self.engine) as session:
            self.assertEqual(
                session.scalar(select(func.count()).select_from(Dialogue)), 0
            )
            self.assertEqual(
                session.scalar(select(func.count()).select_from(Finding)), 0
            )

    def test_wrong_category_and_transcript_rejected_before_insert(self):
        with Session(self.engine) as session, session.begin():
            with self.assertRaises(ValueError):
                self.save(session, category="green")
            self.assertEqual(
                session.scalar(select(func.count()).select_from(Dialogue)), 0
            )
            with self.assertRaises(ValueError):
                store_analysis(
                    session,
                    termination_payload(),
                    work_session_id=self.work_id,
                    source_message_id="bad",
                    occurred_at=self.when,
                    transcript="Клиент: Другое",
                )

    def test_database_rejects_negative_counts_and_invalid_summary_scope(self):
        with (
            Session(self.engine) as session,
            self.assertRaises(IntegrityError),
            session.begin(),
        ):
            row = self.save(session)
            row.checklist_completed_count = -1
            session.flush()
        with (
            Session(self.engine) as session,
            self.assertRaises(IntegrityError),
            session.begin(),
        ):
            session.add(
                Summary(
                    type="manager_daily",
                    manager_id=self.manager_id,
                    location_id=self.location_id,
                    period_start=self.when,
                    period_end=self.when + timedelta(days=1),
                    status="pending",
                    model_name="test",
                    prompt_version="test",
                )
            )
            session.flush()

    def test_postgres_ddl_compiles_and_foreign_keys_have_no_cascade(self):
        self.assertEqual(
            set(Base.metadata.tables) - {"signal_state"},
            {
                "managers",
                "locations",
                "work_sessions",
                "dialogues",
                "dialogue_analyses",
                "analysis_findings",
                "summaries",
                "summary_sources",
            },
        )
        for table in Base.metadata.sorted_tables:
            str(CreateTable(table).compile(dialect=postgresql.dialect()))
            self.assertTrue(all(c.comment for c in table.columns))
            self.assertTrue(
                all(f.ondelete is None for c in table.columns for f in c.foreign_keys)
            )
        self.assertEqual(len(SummarySource.__table__.primary_key.columns), 2)

    def test_utc_roundtrip_rejects_naive_time_and_retains_moscow_instant(self):
        moscow = timezone(timedelta(hours=3))
        with Session(self.engine) as session, session.begin():
            row = self.save(session)
            self.assertEqual(row.created_at.tzinfo, UTC)
        with Session(self.engine) as session, session.begin():
            repeated = store_analysis(
                session,
                termination_payload(),
                work_session_id=self.work_id,
                source_message_id="source:1",
                occurred_at=self.when.astimezone(moscow),
                transcript=TERMINATION_TEXT,
            )
            self.assertIsNotNone(repeated.id)
            with self.assertRaisesRegex(ValueError, "timezone"):
                store_analysis(
                    session,
                    termination_payload(),
                    work_session_id=self.work_id,
                    source_message_id="naive",
                    occurred_at=self.when.replace(tzinfo=None),
                    transcript=TERMINATION_TEXT,
                )

    def test_summary_sources_are_checked_against_scope_and_period(self):
        with Session(self.engine) as session, session.begin():
            analysis = self.save(session)
            summary = Summary(
                type="location_weekly",
                location_id=self.location_id,
                period_start=self.when - timedelta(days=1),
                period_end=self.when + timedelta(days=6),
                status="completed",
                content={"summary": "Demo"},
                completed_at=self.when,
                model_name="test",
                prompt_version="v1",
            )
            store_summary(session, summary, [analysis.id])
            with self.assertRaisesRegex(ValueError, "cannot be overwritten"):
                store_summary(session, summary, [analysis.id])
            self.assertEqual(
                session.scalar(select(func.count()).select_from(SummarySource)), 1
            )
            wrong = Summary(
                type="manager_daily",
                manager_id=self.manager_id + 100,
                period_start=self.when - timedelta(hours=1),
                period_end=self.when + timedelta(hours=1),
                status="pending",
                model_name="test",
                prompt_version="v1",
            )
            with self.assertRaisesRegex(ValueError, "another manager"):
                store_summary(session, wrong, [analysis.id])
            wrong.manager_id = self.manager_id
            wrong.period_end = self.when
            with self.assertRaisesRegex(ValueError, "inside the period"):
                store_summary(session, wrong, [analysis.id])

    def test_cli_store_connects_analysis_to_database(self):
        import os
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        from skynet_llm.cli import main

        with TemporaryDirectory() as directory:
            path = Path(directory) / "visit.txt"
            path.write_text(TERMINATION_TEXT, encoding="utf-8")
            with (
                patch("skynet_llm.cli.analyze_txt", return_value=termination_payload()),
                patch("skynet_llm.cli.create_engine", return_value=self.engine),
                patch.object(self.engine, "dispose"),
                patch.dict(os.environ, {"DATABASE_URL": "sqlite://"}),
            ):
                code = main(
                    [
                        str(path),
                        "--store",
                        "--work-session-id",
                        str(self.work_id),
                        "--source-message-id",
                        "cli:1",
                        "--occurred-at",
                        self.when.isoformat(),
                        "--output",
                        str(Path(directory) / "result.json"),
                    ]
                )
            self.assertEqual(code, 0)
        with Session(self.engine) as session:
            self.assertEqual(
                session.scalar(select(Dialogue)).source_message_id, "cli:1"
            )

    def test_missing_feedback_is_sql_null(self):
        review = termination_review()
        review["client_feedback"] = None
        with Session(self.engine) as session, session.begin():
            self.save(session, termination_payload(review))
        with Session(self.engine) as session:
            self.assertIsNotNone(
                session.scalar(
                    select(DialogueAnalysis).where(
                        DialogueAnalysis.client_feedback.is_(None)
                    )
                )
            )


if __name__ == "__main__":
    unittest.main()
