"""Session lifecycle, concurrent requests, Moscow clocks and finalised-day guard."""

import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from unittest.mock import patch

from signal_test_data import create_access_test_data

from skynet_llm.signal.catalog import AccessPolicy, CatalogService, DemoSessionService
from skynet_llm.signal.clock import (
    DEMO_NOW,
    FrozenClock,
    SystemClock,
    day_bounds,
    week_bounds,
    work_date,
)
from skynet_llm.signal.domain import WorkSessionRecord
from skynet_llm.signal.errors import AppError
from skynet_llm.signal.fixtures import CURRENT_DISPATCH_ID
from skynet_llm.signal.work import WorkSessionService


class WorkTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = create_access_test_data()
        self.repository = self.data.repository
        self.catalog = self.data.catalog
        self.clock = FrozenClock()
        self.policy = AccessPolicy(self.repository, self.catalog)
        self.auth = DemoSessionService(self.repository, self.data.accounts)
        self.supervisor = self.auth.resolve(self.auth.create("supervisor")[0])
        self.limited = self.auth.resolve(self.auth.create("supervisor-limited")[0])
        self.manager = self.auth.resolve(self.auth.create("manager-1")[0])
        self.service = WorkSessionService(
            self.repository, self.catalog, self.policy, self.clock
        )

    def assert_status(self, status, function, *args) -> None:
        with self.assertRaises(AppError) as caught:
            function(*args)
        self.assertEqual(caught.exception.status, status)

    def test_open_reuses_and_close_is_idempotent(self) -> None:
        key = f"{CURRENT_DISPATCH_ID}-manager-1"
        self.assertEqual(self.service.open(self.supervisor, key).id, "101")
        closed = self.service.close(self.supervisor, "101")
        self.assertEqual(closed.ended_at, DEMO_NOW)
        self.clock.advance(timedelta(minutes=1))
        self.assertEqual(self.service.close(self.supervisor, "101"), closed)
        new = self.service.open(self.supervisor, key)
        self.assertNotEqual(new.id, "101")
        self.assertEqual(
            self.catalog.snapshot().assignments[key].work_session_ids, ("101", new.id)
        )
        self.assertIsNotNone(self.repository.snapshot().work_sessions["101"].ended_at)

    def test_concurrent_open_and_close(self) -> None:
        assignment_id = "dispatch-2-2026-11-29-manager-5"
        with ThreadPoolExecutor(max_workers=6) as pool:
            opened = list(
                pool.map(
                    lambda _: self.service.open(self.supervisor, assignment_id),
                    range(12),
                )
            )
        self.assertEqual(len({s.id for s in opened}), 1)
        session_id = opened[0].id
        with ThreadPoolExecutor(max_workers=6) as pool:
            closed = list(
                pool.map(
                    lambda _: self.service.close(self.supervisor, session_id), range(12)
                )
            )
        self.assertEqual(len({s.ended_at for s in closed}), 1)
        self.assertEqual(
            len(self.catalog.snapshot().assignments[assignment_id].work_session_ids), 1
        )

    def test_role_scope_inactive_and_unknown_assignment(self) -> None:
        self.assert_status(
            403, self.service.open, self.manager, f"{CURRENT_DISPATCH_ID}-manager-1"
        )
        self.assert_status(403, self.service.close, self.manager, "101")
        self.assert_status(
            404, self.service.open, self.limited, "dispatch-1-first-manager-3"
        )
        self.assert_status(404, self.service.close, self.limited, "103")
        self.assert_status(404, self.service.open, self.supervisor, "missing")
        self.assert_status(
            403,
            self.service.open,
            self.supervisor,
            "dispatch-6-inactive-today-manager-24",
        )
        self.assert_status(404, self.service.close, self.supervisor, "missing")

    def test_finalise_blocks_new_session_not_close_alone(self) -> None:
        self.assert_status(
            409, self.service.finalise_day, self.supervisor, "1", date(2026, 11, 29)
        )
        self.service.close(self.supervisor, "101")
        # Close is not day finalisation: reopening means creating a new session.
        key = f"{CURRENT_DISPATCH_ID}-manager-1"
        another = self.service.open(self.supervisor, key)
        self.service.close(self.supervisor, another.id)
        self.service.finalise_day(self.supervisor, "1", date(2026, 11, 29))
        self.service.finalise_day(self.supervisor, "1", date(2026, 11, 29))
        self.assert_status(409, self.service.open, self.supervisor, key)
        raw = WorkSessionRecord(
            id="999",
            manager_id="1",
            location_id="1",
            mobile_office_id="office-1",
            started_at=DEMO_NOW,
        )
        self.assert_status(409, self.repository.insert, raw)
        self.assertIsNotNone(self.repository.snapshot().work_sessions["101"].ended_at)

    def test_finalise_history_requires_all_locations(self) -> None:
        self.assert_status(
            404, self.service.finalise_day, self.limited, "1", date(2026, 11, 28)
        )
        self.assertNotIn(
            ("1", date(2026, 11, 28)), self.repository.snapshot().finalised_days
        )
        self.service.finalise_day(self.supervisor, "1", date(2026, 11, 28))
        self.assertIn(
            ("1", date(2026, 11, 28)), self.repository.snapshot().finalised_days
        )

    def test_clock_date_mismatch_and_no_reopen(self) -> None:
        self.clock.set(DEMO_NOW + timedelta(days=1))
        self.assert_status(
            409, self.service.open, self.supervisor, "dispatch-2-2026-11-29-manager-5"
        )
        self.assert_status(409, self.service.close, self.supervisor, "101")
        self.clock.set(DEMO_NOW)
        self.service.close(self.supervisor, "101")
        old = self.repository.snapshot().work_sessions["101"]
        reopened = WorkSessionRecord(**{**old.__dict__, "ended_at": None})
        self.assert_status(409, self.repository.update_session, reopened)

    def test_work_list_is_scoped_and_does_not_infer_assignment(self) -> None:
        listed = self.service.list(self.limited)
        self.assertEqual({s.id for s in listed.items}, {"91", "101", "102"})
        self.assertTrue(all(s.location_id == "1" for s in listed.items))
        self.assert_status(403, self.service.list, self.manager)
        with self.assertRaises(AppError) as caught:
            self.service.list(self.limited, location_id="4")
        self.assertEqual(caught.exception.status, 404)
        self.catalog.set_available(False)
        listed = self.service.list(self.limited)
        self.assertTrue(all(s.assignment_id is None for s in listed.items))
        self.assertEqual({s.id for s in listed.items}, {"91", "101", "102"})

    def test_repository_and_schedule_rollback_together(self) -> None:
        assignment_id = "dispatch-2-2026-11-29-manager-5"
        before = self.repository.snapshot()
        original = self.catalog.replace_schedule

        def fail_after_write(*args, **kwargs):
            original(*args, **kwargs)
            raise RuntimeError("injected post-write failure")

        with patch.object(
            self.catalog, "replace_schedule", side_effect=fail_after_write
        ):
            with self.assertRaises(RuntimeError):
                self.service.open(self.supervisor, assignment_id)
        self.assertEqual(self.repository.snapshot().work_sessions, before.work_sessions)
        self.assertEqual(
            self.catalog.snapshot().assignments[assignment_id].work_session_ids, ()
        )

    def test_explicit_schedule_batch_create_and_failed_update_rolls_back(self) -> None:
        snap = self.catalog.snapshot()
        service = CatalogService(self.repository, self.catalog, self.policy)
        dispatch = snap.dispatches[CURRENT_DISPATCH_ID].model_copy(
            update={"id": "extra"}
        )
        assignments = [
            a.model_copy(
                update={
                    "id": f"extra-{a.manager_id}",
                    "dispatch_id": "extra",
                    "work_session_ids": (),
                }
            )
            for a in snap.assignments.values()
            if a.dispatch_id == CURRENT_DISPATCH_ID
        ]
        saved = service.save_assignments(self.limited, assignments, [dispatch])
        self.assertEqual(len(saved), 2)
        bad = assignments[0].model_copy(update={"work_session_ids": ("101",)})
        self.assert_status(422, service.save_assignments, self.supervisor, [bad])
        self.assertEqual(
            self.catalog.snapshot().assignments[bad.id].work_session_ids, ()
        )


class ClockTests(unittest.TestCase):
    def test_moscow_midnight_and_week(self) -> None:
        instant = datetime(2026, 11, 28, 21, tzinfo=UTC)
        self.assertEqual(
            work_date(instant - timedelta(microseconds=1)), date(2026, 11, 28)
        )
        self.assertEqual(work_date(instant), date(2026, 11, 29))
        self.assertEqual(
            day_bounds(date(2026, 11, 29)), (instant, instant + timedelta(days=1))
        )
        start, end = week_bounds(date(2026, 11, 29))
        self.assertEqual(start, datetime(2026, 11, 22, 21, tzinfo=UTC))
        self.assertEqual(end, datetime(2026, 11, 29, 21, tzinfo=UTC))
        self.assertEqual(week_bounds(date(2026, 11, 30))[0], end)

    def test_aware_clocks(self) -> None:
        clock = FrozenClock()
        self.assertEqual(clock.now(), DEMO_NOW)
        self.assertEqual(
            clock.advance(timedelta(seconds=1)), DEMO_NOW + timedelta(seconds=1)
        )
        with self.assertRaises(ValueError):
            clock.set(datetime(2026, 11, 29))
        self.assertEqual(SystemClock().now().utcoffset(), timedelta(0))


if __name__ == "__main__":
    unittest.main()
