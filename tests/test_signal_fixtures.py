"""Seed composition and independent source coverage (not report formula tests)."""

import unittest
from dataclasses import replace

from skynet_llm.contracts import parse_txt
from skynet_llm.signal import dto
from skynet_llm.signal.clock import day_bounds, work_date
from skynet_llm.signal.fixtures import (
    CURRENT_DISPATCH_ID,
    RED_EXAMPLE_KEY,
    bundled_red_dialogue,
    create_demo_data,
)
from skynet_llm.signal.ports import Source
from skynet_llm.viewer import load_examples


class FixtureTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = create_demo_data()

    def test_eight_tables_and_schedule_shape(self) -> None:
        snapshot = self.data.repository.snapshot()
        catalog = self.data.catalog.snapshot()
        self.assertEqual(len(snapshot.locations), 4)
        self.assertEqual(
            snapshot.locations["1"].settlement, snapshot.locations["4"].settlement
        )
        self.assertEqual(len(snapshot.managers), 24)
        self.assertFalse(snapshot.managers["24"].is_active)
        self.assertFalse(snapshot.dialogue_analyses)
        self.assertFalse(snapshot.analysis_findings)
        self.assertFalse(snapshot.summaries)
        self.assertFalse(snapshot.summary_sources)
        self.data.catalog.validate(snapshot, demo_shape=True)
        self.assertEqual(len(catalog.teams), 6)
        for dispatch in catalog.dispatches.values():
            self.assertEqual(
                len(
                    [
                        a
                        for a in catalog.assignments.values()
                        if a.dispatch_id == dispatch.id
                    ]
                ),
                2,
            )
        self.assertEqual(
            len(
                {
                    d.location_id
                    for d in catalog.dispatches.values()
                    if d.team_id == "team-1"
                }
            ),
            2,
        )

    def test_current_scope_20_new_3_applications_2_existing(self) -> None:
        snap = self.data.repository.snapshot()
        catalog = self.data.catalog.snapshot()
        ids = {
            key
            for assignment in catalog.assignments.values()
            if assignment.dispatch_id == CURRENT_DISPATCH_ID
            for key in assignment.work_session_ids
        }
        self.assertEqual(ids, {"101", "102"})
        dialogues = [d for d in snap.dialogues.values() if d.work_session_id in ids]
        attrs = {a.dialogue_id: a for a in self.data.sources.attributes.records}
        new = [d for d in dialogues if attrs[d.id].client_type == dto.ClientType.NEW]
        existing = [
            d for d in dialogues if attrs[d.id].client_type == dto.ClientType.EXISTING
        ]
        self.assertEqual(len(new), 20)
        self.assertEqual(
            sum(d.outcome == dto.Outcome.APPLICATION_CREATED for d in new), 3
        )
        self.assertEqual(
            sum(d.outcome == dto.Outcome.APPLICATION_DECLINED for d in new), 17
        )
        self.assertEqual(len(existing), 2)
        self.assertTrue(
            all(d.outcome == dto.Outcome.CONTRACT_TERMINATION for d in existing)
        )
        self.assertEqual(len(self.data.sources.applications.records), 3)
        self.assertEqual(len(self.data.sources.activations.records), 2)
        self.assertEqual(len(self.data.sources.disconnections.records), 1)
        self.assertEqual(
            self.data.sources.disconnections.records[0].origin_dialogue_id, "21"
        )
        self.assertTrue(all(d.external_application_id for d in new[:3]))

    def test_first_shifts_and_cross_location_history(self) -> None:
        snap = self.data.repository.snapshot()
        for manager_id in ("3", "4"):
            sessions = [
                s for s in snap.work_sessions.values() if s.manager_id == manager_id
            ]
            self.assertEqual(len(sessions), 1)
            self.assertFalse(
                [
                    d
                    for d in snap.dialogues.values()
                    if d.work_session_id == sessions[0].id
                ]
            )
        previous = [snap.work_sessions[key] for key in ("91", "92")]
        self.assertEqual({s.location_id for s in previous}, {"1", "2"})
        self.assertTrue(all(s.manager_id == "1" for s in previous))
        for session in snap.work_sessions.values():
            start, end = day_bounds(work_date(session.started_at))
            self.assertTrue(start <= session.started_at < end)
            if session.ended_at is not None:
                self.assertTrue(start <= session.ended_at < end)
        self.assertEqual(
            len(
                [
                    d
                    for d in snap.dialogues.values()
                    if d.work_session_id in {"91", "92"}
                ]
            ),
            2,
        )

    def test_red_transcript_exact_bundled_payload_and_green_registered_line(
        self,
    ) -> None:
        text, replies = bundled_red_dialogue()
        payload = next(
            e["payload"] for e in load_examples() if e["id"] == RED_EXAMPLE_KEY
        )
        self.assertEqual(
            [r.model_dump() for r in replies],
            payload["result"]["transcript"]["replies"],
        )
        self.assertEqual(
            [r.model_dump() for r in parse_txt(text).replies],
            [r.model_dump() for r in replies],
        )
        snapshot = self.data.repository.snapshot()
        self.assertEqual(snapshot.dialogues["4"].transcript, text)
        self.assertIn("заявка зарегистрирована", snapshot.dialogues["1"].transcript)

    def test_sources_validate_and_coverage_flags_are_independent(self) -> None:
        sources = self.data.sources
        sources.validate(self.data.repository.snapshot())
        unavailable = replace(sources, disconnections=Source(available=False))
        partial = replace(
            sources, activations=Source(sources.activations.records, partial=True)
        )
        self.assertEqual(unavailable.disconnections.coverage, dto.Coverage.UNAVAILABLE)
        self.assertEqual(partial.activations.coverage, dto.Coverage.PARTIAL)
        self.assertEqual(unavailable.applications.coverage, dto.Coverage.COMPLETE)
        invalid = sources.applications.records[0].model_copy(
            update={"origin_dialogue_id": "999"}
        )
        with self.assertRaises(ValueError):
            replace(sources, applications=Source((invalid,))).validate(
                self.data.repository.snapshot()
            )
        with self.assertRaises(ValueError):
            replace(
                sources, applications=Source(sources.applications.records * 2)
            ).validate(self.data.repository.snapshot())


if __name__ == "__main__":
    unittest.main()
