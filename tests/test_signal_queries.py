"""Authorized dialogue views preserve nulls, source types and full evidence."""

import unittest

from skynet_llm.signal import dto
from skynet_llm.signal.catalog import AccessPolicy, DemoSessionService
from skynet_llm.signal.errors import AppError
from skynet_llm.signal.fixtures import create_demo_data
from skynet_llm.signal.queries import DialogueQueries


class DialogueQueryTests(unittest.TestCase):
    def setUp(self):
        self.data = create_demo_data()
        self.auth = DemoSessionService(self.data.repository, self.data.accounts)
        self.policy = AccessPolicy(self.data.repository, self.data.catalog)
        self.attributes = {
            row.dialogue_id: row for row in self.data.sources.attributes.records
        }
        self.queries = DialogueQueries(
            self.data.repository,
            self.policy,
            attributes=lambda: self.attributes,
        )
        token, _ = self.auth.create("manager-1")
        self.manager = self.auth.resolve(token)
        token, _ = self.auth.create("supervisor")
        self.supervisor = self.auth.resolve(token)

    def test_foreign_and_missing_dialogue_are_same_404(self):
        snapshot = self.data.repository.snapshot()
        foreign = next(
            row
            for row in snapshot.dialogues.values()
            if snapshot.work_sessions[row.work_session_id].manager_id != "1"
        )
        for identifier in [foreign.id, "999999"]:
            with (
                self.subTest(identifier=identifier),
                self.assertRaises(AppError) as captured,
            ):
                self.queries.review(self.manager, identifier)
            self.assertEqual(captured.exception.status, 404)

    def test_personal_and_supervisor_routes_enforce_roles(self):
        with self.assertRaises(AppError) as captured:
            self.queries.list(self.manager, "101")
        self.assertEqual(captured.exception.status, 403)
        with self.assertRaises(AppError) as captured:
            self.queries.list(self.supervisor, "101", personal=True)
        self.assertEqual(captured.exception.status, 403)
        self.assertIsInstance(
            self.queries.list(self.manager, "101", personal=True), dto.DialogueList
        )

    def test_foreign_session_list_is_hidden(self):
        with self.assertRaises(AppError) as captured:
            self.queries.list(self.manager, "102", personal=True)
        self.assertEqual(captured.exception.status, 404)

    def test_full_replies_no_analysis_no_findings(self):
        response = self.queries.review(self.supervisor, "4")
        source = self.data.repository.snapshot().dialogues["4"]
        self.assertEqual(response.replies, list(source.replies))
        self.assertEqual(response.analysis_status, dto.AnalysisStatus.NOT_ANALYZED)
        self.assertIsNone(response.checklist)
        self.assertEqual(response.findings, [])
        self.assertEqual(response.client_type, dto.ClientType.NEW)

    def test_no_type_is_inferred_from_category(self):
        self.attributes.pop("1")
        response = self.queries.review(self.supervisor, "1")
        self.assertEqual(response.category, dto.Category.GREEN)
        self.assertEqual(response.client_type, dto.ClientType.UNKNOWN)

    def test_analysis_state_hook_cannot_fake_an_accepted_analysis(self):
        queries = DialogueQueries(
            self.data.repository,
            self.policy,
            analysis_state=lambda identifier: dto.AnalysisStatus.COMPLETED,
        )
        response = queries.review(self.supervisor, "4")
        self.assertEqual(response.analysis_status, dto.AnalysisStatus.NOT_ANALYZED)

    def test_delayed_and_failed_analysis_state_is_explicit(self):
        for state in [dto.AnalysisStatus.QUEUED, dto.AnalysisStatus.FAILED]:
            with self.subTest(state=state):
                queries = DialogueQueries(
                    self.data.repository,
                    self.policy,
                    analysis_state=lambda identifier: state,
                )
                response = queries.review(self.supervisor, "4")
                self.assertEqual(response.analysis_status, state)
                self.assertEqual(response.findings, [])

    def test_sorting_and_empty_accessible_collection(self):
        items = self.queries.list(self.supervisor, "101").items
        keys = [(row.occurred_at, int(row.id)) for row in items]
        self.assertEqual(keys, sorted(keys, reverse=True))
        empty = self.queries.list(self.supervisor, "103")
        self.assertEqual(empty.items, [])
        self.assertIsNone(empty.next_cursor)
