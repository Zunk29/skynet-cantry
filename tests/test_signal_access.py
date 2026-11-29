"""Object-scoped authorization, history, server accounts and catalog failures."""

import unittest
from datetime import date

from test_signal_storage import analysis_record, daily_content, summary_record

from skynet_llm.signal import dto
from skynet_llm.signal.catalog import (
    AccessPolicy,
    Account,
    AssignmentRecord,
    CatalogService,
    DemoCatalog,
    DemoSessionService,
)
from skynet_llm.signal.domain import WorkSessionRecord
from skynet_llm.signal.errors import AppError
from skynet_llm.signal.fixtures import CURRENT_DISPATCH_ID, create_demo_data


class AccessTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = create_demo_data()
        self.repository = self.data.repository
        self.catalog = self.data.catalog
        self.policy = AccessPolicy(self.repository, self.catalog)
        self.auth = DemoSessionService(self.repository, self.data.accounts)
        self.supervisor = self.auth.resolve(self.auth.create("supervisor")[0])
        self.limited = self.auth.resolve(self.auth.create("supervisor-limited")[0])
        self.manager = self.auth.resolve(self.auth.create("manager-1")[0])

    def assert_status(self, status: int, function, *args, **kwargs) -> None:
        with self.assertRaises(AppError) as caught:
            function(*args, **kwargs)
        self.assertEqual(caught.exception.status, status)
        self.assertNotIn("traceback", caught.exception.message.lower())

    def test_server_token_is_not_account_id_and_has_no_public_dto_field(self) -> None:
        token, me = self.auth.create("manager-1")
        self.assertNotEqual(token, "manager-1")
        self.assertEqual(me.manager_id, "1")
        self.assertNotIn("token", me.model_dump())
        self.assert_status(401, self.auth.resolve, "manager-1")
        self.assert_status(401, self.auth.resolve, None)
        self.auth.revoke(token)
        self.assert_status(401, self.auth.me, token)
        self.assertEqual(len(self.auth.accounts().items), 26)

    def test_foreign_and_absent_ids_same_404(self) -> None:
        self.assertEqual(self.policy.session(self.manager, "101").manager_id, "1")
        self.assertEqual(self.policy.dialogue(self.manager, "1").work_session_id, "101")
        for sid in ("102", "missing", 101):
            self.assert_status(404, self.policy.session, self.manager, sid)
        for did in ("4", "missing", 1):
            self.assert_status(404, self.policy.dialogue, self.manager, did)
        self.assert_status(403, self.policy.require_supervisor, self.manager)
        self.assert_status(403, self.policy.team_sessions, self.manager, "team-1")

    def test_inactive_manager_forbidden_but_supervisor_history_survives(self) -> None:
        self.assert_status(403, self.auth.create, "manager-24")
        account = next(a for a in self.data.accounts if a.id == "manager-24")
        self.assert_status(403, self.policy.session, account, "124")
        self.assertEqual(self.policy.session(self.supervisor, "124").manager_id, "24")

    def test_history_and_location_ids_not_names(self) -> None:
        self.assertEqual(self.policy.session(self.manager, "92").location_id, "2")
        self.assert_status(404, self.policy.session, self.limited, "92")
        self.assertEqual(self.policy.session(self.limited, "91").location_id, "1")
        visible = self.policy.allowed_sessions(self.limited)
        self.assertTrue(all(s.location_id == "1" for s in visible))
        grant = Account(
            id="granted",
            name="Доступ к сессии",
            role=dto.Role.SUPERVISOR,
            allowed_session_ids=("92",),
        )
        self.assertEqual(self.policy.session(grant, "92").id, "92")
        self.assert_status(404, self.policy.session, grant, "91")

    def test_team_scope_uses_explicit_session_ids_not_date_office_or_manager(
        self,
    ) -> None:
        original = self.repository.snapshot().work_sessions["101"]
        unassigned = WorkSessionRecord(**{**original.__dict__, "id": "999"})
        self.repository.insert(unassigned)
        team_sessions = self.policy.team_sessions(
            self.supervisor,
            "team-1",
            from_date=date(2026, 11, 29),
            to_date=date(2026, 11, 29),
        )
        self.assertEqual({s.id for s in team_sessions}, {"101", "102", "103", "104"})
        self.assertNotIn("999", {s.id for s in team_sessions})
        dispatch_sessions = self.policy.dispatch_sessions(
            self.limited, CURRENT_DISPATCH_ID
        )
        self.assertEqual({s.id for s in dispatch_sessions}, {"101", "102"})
        self.assert_status(
            404, self.policy.dispatch_sessions, self.limited, "dispatch-1-first"
        )

    def test_disabled_catalog_keeps_point_session_access(self) -> None:
        self.catalog.set_available(False)
        service = CatalogService(self.repository, self.catalog, self.policy)
        teams = service.teams(self.supervisor)
        self.assertEqual(teams.coverage, dto.Coverage.UNAVAILABLE)
        self.assertEqual(teams.items, [])
        self.assertEqual(teams.reason_code, "schedule_unavailable")
        self.assertEqual(self.policy.session(self.limited, "101").id, "101")
        self.assert_status(503, self.policy.team_sessions, self.supervisor, "team-1")

    def test_summary_requires_every_source_not_just_owner(self) -> None:
        for did, aid in (("91", "1"), ("92", "2")):
            self.repository.save_analysis(analysis_record(did, aid), [])
        record = self.repository.reserve_summary(
            summary_record(value=date(2026, 11, 28), manager_id="1")
        )
        self.repository.publish_summary(record.id, daily_content(record), ["1", "2"])
        self.assert_status(404, self.policy.summary, self.limited, record.id)
        self.assertEqual(self.policy.summary(self.supervisor, record.id).id, record.id)
        self.assertEqual(self.policy.summary(self.manager, record.id).id, record.id)
        other = self.auth.resolve(self.auth.create("manager-2")[0])
        self.assert_status(404, self.policy.summary, other, record.id)

    def test_catalog_rejects_historical_membership_mismatch_and_duplicate_session(
        self,
    ) -> None:
        snap = self.catalog.snapshot()
        members = [
            m.model_copy(update={"valid_from": date(2026, 11, 29)})
            if m.manager_id == "1"
            else m
            for m in snap.memberships
        ]

        def construct(memberships, assignments):
            return DemoCatalog(
                self.repository,
                teams=list(snap.teams.values()),
                memberships=memberships,
                dispatches=list(snap.dispatches.values()),
                assignments=assignments,
                mobile_offices=snap.mobile_offices,
            )

        with self.assertRaises(ValueError):
            construct(members, list(snap.assignments.values()))
        assignments = [
            AssignmentRecord(**{**a.__dict__, "work_session_ids": ("101",)})
            if a.id == "dispatch-1-2026-11-28-a-manager-1"
            else a
            for a in snap.assignments.values()
        ]
        with self.assertRaises(ValueError):
            construct(snap.memberships, assignments)

    def test_assignment_update_authorization_and_atomic_invalid_batch(self) -> None:
        service = CatalogService(self.repository, self.catalog, self.policy)
        assignments = self.catalog.snapshot().assignments
        foreign = assignments["dispatch-1-first-manager-3"]
        self.assert_status(403, service.save_assignments, self.manager, [foreign])
        self.assert_status(404, service.save_assignments, self.limited, [foreign])
        own = assignments[f"{CURRENT_DISPATCH_ID}-manager-1"]
        invalid = AssignmentRecord(**{**own.__dict__, "manager_id": "5"})
        self.assert_status(422, service.save_assignments, self.supervisor, [invalid])
        self.assertEqual(self.catalog.snapshot().assignments, assignments)

    def test_catalog_lists_filter_all_identifiers_by_server_account(self) -> None:
        service = CatalogService(self.repository, self.catalog, self.policy)
        self.assertEqual({x.id for x in service.locations(self.limited).items}, {"1"})
        self.assertEqual(
            {x.id for x in service.mobile_offices(self.limited).items}, {"office-1"}
        )
        self.assertEqual(
            {x.id for x in service.managers(self.limited).items}, {"1", "2", "17", "18"}
        )
        self.assertTrue(
            all(
                x.location_id == "1"
                for x in service.dispatches(self.limited, "1").items
            )
        )
        self.assert_status(404, service.dispatches, self.limited, "4")
        self.assert_status(403, service.locations, self.manager)
        visible = service.assignments(self.limited)
        dispatches = self.catalog.snapshot().dispatches
        self.assertTrue(
            all(dispatches[a.dispatch_id].location_id == "1" for a in visible.items)
        )
        self.catalog.set_available(False)
        self.assertEqual(
            service.assignments(self.limited).coverage, dto.Coverage.UNAVAILABLE
        )
        self.assertEqual(
            service.dispatches(self.limited, "1").coverage, dto.Coverage.UNAVAILABLE
        )


if __name__ == "__main__":
    unittest.main()
