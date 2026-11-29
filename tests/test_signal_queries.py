"""Authorized dialogue views preserve nulls, source types and full evidence."""

import unittest
from datetime import UTC, date, datetime

from signal_test_data import create_access_test_data

from skynet_llm.signal import dto
from skynet_llm.signal.catalog import (
    AccessPolicy,
    CatalogService,
    DemoSessionService,
)
from skynet_llm.signal.clock import FrozenClock
from skynet_llm.signal.domain import WorkSessionRecord
from skynet_llm.signal.errors import AppError
from skynet_llm.signal.fixtures import CURRENT_DISPATCH_ID, create_demo_data
from skynet_llm.signal.queries import CollectionQueries, DialogueQueries
from skynet_llm.signal.work import WorkSessionService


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


class CollectionQueryTests(unittest.TestCase):
    def setUp(self):
        self.data = create_access_test_data()
        repository = self.data.repository
        self.policy = AccessPolicy(repository, self.data.catalog)
        self.auth = DemoSessionService(repository, self.data.accounts)
        catalog = CatalogService(repository, self.data.catalog, self.policy)
        work = WorkSessionService(
            repository, self.data.catalog, self.policy, FrozenClock()
        )
        self.queries = CollectionQueries(repository, catalog, work)
        self.supervisor = self.auth.resolve(self.auth.create("supervisor")[0])
        self.limited = self.auth.resolve(self.auth.create("supervisor-limited")[0])
        self.manager = self.auth.resolve(self.auth.create("manager-1")[0])

    def test_sessions_match_all_filters_and_explicit_assignment_only(self):
        self.data.repository.insert(
            WorkSessionRecord(
                id="901",
                manager_id="1",
                location_id="1",
                mobile_office_id="office-1",
                started_at=datetime(2026, 11, 29, 8, tzinfo=UTC),
            )
        )
        result = self.queries.sessions(
            self.supervisor,
            location_id="1",
            manager_id="1",
            assignment_id=f"{CURRENT_DISPATCH_ID}-manager-1",
            dispatch_id=CURRENT_DISPATCH_ID,
        )
        self.assertEqual([s.id for s in result.items], ["101"])
        mismatched = self.queries.sessions(
            self.supervisor,
            manager_id="2",
            assignment_id=f"{CURRENT_DISPATCH_ID}-manager-1",
        )
        self.assertEqual(mismatched.items, [])
        dated = self.queries.sessions(
            self.supervisor,
            manager_id="1",
            from_date=date(2026, 11, 28),
            to_date=date(2026, 11, 28),
        )
        self.assertEqual({s.id for s in dated.items}, {"91", "92"})

    def test_session_period_uses_moscow_start_not_utc_date(self):
        for identifier, minute in (("901", 59), ("902", 0)):
            self.data.repository.insert(
                WorkSessionRecord(
                    id=identifier,
                    manager_id="5",
                    location_id="1",
                    mobile_office_id="office-1",
                    started_at=datetime(
                        2026, 11, 28, 20 if minute else 21, minute, tzinfo=UTC
                    ),
                )
            )
        for value, expected in (
            (date(2026, 11, 28), {"901"}),
            (date(2026, 11, 29), {"902"}),
        ):
            result = self.queries.sessions(
                self.supervisor, manager_id="5", from_date=value, to_date=value
            )
            self.assertEqual({s.id for s in result.items}, expected)

    def test_assignment_and_dispatch_periods_use_dispatch_work_date(self):
        result = self.queries.assignments(
            self.supervisor,
            manager_id="1",
            from_date=date(2026, 11, 28),
            to_date=date(2026, 11, 28),
        )
        self.assertEqual(
            {a.dispatch_id for a in result.items},
            {"dispatch-1-2026-11-28-a", "dispatch-1-2026-11-28-b"},
        )
        exact = self.queries.assignments(
            self.supervisor, manager_id="1", dispatch_id=CURRENT_DISPATCH_ID
        )
        self.assertEqual(
            [a.id for a in exact.items], [f"{CURRENT_DISPATCH_ID}-manager-1"]
        )
        dispatches = self.queries.dispatches(
            self.supervisor,
            "1",
            from_date=date(2026, 11, 28),
            to_date=date(2026, 11, 28),
        )
        self.assertEqual([d.id for d in dispatches.items], ["dispatch-1-2026-11-28-a"])

    def test_nonintersecting_period_and_unknown_filter_ids_are_empty(self):
        for method in (
            self.queries.sessions,
            self.queries.assignments,
            lambda account, **kw: self.queries.dispatches(account, "1", **kw),
        ):
            result = method(
                self.supervisor,
                from_date=date(2099, 1, 1),
                to_date=date(2099, 1, 2),
            )
            self.assertEqual(result.items, [])
            self.assertIsNone(result.next_cursor)
        for filters in (
            {"assignment_id": "does-not-exist"},
            {"dispatch_id": "does-not-exist"},
            {"manager_id": "999"},
            {"location_id": "999"},
        ):
            self.assertEqual(
                self.queries.sessions(self.supervisor, **filters).items, []
            )
        self.assertEqual(
            self.queries.assignments(
                self.supervisor, dispatch_id="does-not-exist"
            ).items,
            [],
        )

    def test_filter_validation_is_safe_400_in_query_layer(self):
        for method in (self.queries.sessions, self.queries.assignments):
            for filters in (
                {"from_date": date(2026, 11, 29)},
                {"to_date": date(2026, 11, 29)},
                {
                    "from_date": date(2026, 11, 29),
                    "to_date": date(2026, 11, 28),
                },
                {"from_date": "secret-invalid"},
                {"manager_id": 1},
                {"manager_id": "01"},
                {"dispatch_id": ""},
            ):
                with (
                    self.subTest(filters=filters),
                    self.assertRaises(AppError) as caught,
                ):
                    method(self.supervisor, **filters)
                self.assertEqual(caught.exception.status, 400)
                self.assertEqual(caught.exception.code, dto.ErrorCode.INVALID_FILTER)
                self.assertNotIn("secret", caught.exception.message)

    def test_collection_dispatch_and_date_filters_intersect_without_exclusivity(self):
        for method in (self.queries.sessions, self.queries.assignments):
            result = method(
                self.supervisor,
                dispatch_id=CURRENT_DISPATCH_ID,
                from_date=date(2026, 11, 29),
                to_date=date(2026, 11, 29),
            )
            self.assertEqual(len(result.items), 2)
            self.assertTrue(
                all(r.dispatch_id == CURRENT_DISPATCH_ID for r in result.items)
            )
            empty = method(
                self.supervisor,
                dispatch_id=CURRENT_DISPATCH_ID,
                from_date=date(2026, 11, 28),
                to_date=date(2026, 11, 28),
            )
            self.assertEqual(empty.items, [])
        # The accepted overview/evidence DTO retains its different contract.
        with self.assertRaises(ValueError):
            dto.DateRangeQuery(
                dispatch_id=CURRENT_DISPATCH_ID,
                from_date=date(2026, 11, 29),
                to_date=date(2026, 11, 29),
            )

    def test_filters_do_not_expand_scope_and_direct_location_retains_404(self):
        for method in (self.queries.sessions, self.queries.assignments):
            with self.assertRaises(AppError) as caught:
                method(self.manager, manager_id="1")
            self.assertEqual(caught.exception.status, 403)
            self.assertEqual(method(self.limited, manager_id="3").items, [])
        self.assertEqual(
            self.queries.sessions(
                self.limited, assignment_id="dispatch-1-first-manager-3"
            ).items,
            [],
        )
        with self.assertRaises(AppError) as caught:
            self.queries.dispatches(self.limited, "2")
        self.assertEqual(caught.exception.status, 404)
        self.data.catalog.set_available(False)
        assignments = self.queries.assignments(self.limited, manager_id="1")
        self.assertEqual(assignments.coverage, dto.Coverage.UNAVAILABLE)
        self.assertEqual(assignments.reason_code, "schedule_unavailable")
        self.assertEqual(
            {s.id for s in self.queries.sessions(self.limited).items},
            {"91", "101", "102"},
        )
