"""Acceptance cases for M05 phase A; only synthetic visit and event data."""

from __future__ import annotations

import unittest
from dataclasses import FrozenInstanceError, replace
from datetime import date, datetime, timedelta, timezone

from skynet_llm.signal import dto
from skynet_llm.signal import metrics as m
from skynet_llm.signal.reporting import (
    build_loss_evidence,
    build_overview,
    moscow_period,
)

START = datetime(2026, 11, 27, 21, tzinfo=timezone.utc)
PERIOD = moscow_period(date(2026, 11, 28))
NOW = START + timedelta(days=1)
SCOPE = dto.Scope(kind=dto.ScopeKind.LOCATION, id="1")


def visit(
    number: int,
    *,
    client: dto.ClientType = dto.ClientType.NEW,
    outcome: dto.Outcome = dto.Outcome.APPLICATION_DECLINED,
) -> m.DialogueFacts:
    return m.DialogueFacts(
        id=str(number),
        occurred_at=START + timedelta(hours=1),
        client_type=client,
        outcome=outcome,
    )


def finding(
    code: str = "ask",
    *,
    action: str | None = "Задайте уточняющий вопрос.",
    client_problem: bool = False,
    title: str = "Стоимость",
) -> dto.Finding:
    return dto.Finding(
        kind=dto.FindingKind.CLIENT_PROBLEM
        if client_problem
        else dto.FindingKind.MANAGER_ERROR,
        title=title,
        description="Описание основания.",
        guideline_item=None if client_problem else code,
        recommendation=action,
        evidence_basis=dto.EvidenceBasis.EXPLICIT_STATEMENT,
        verification_state=dto.VerificationState.REPORTED,
        evidence=[
            dto.Evidence(
                reply_id="r1",
                role=dto.ReplyRole.VISITOR,
                text="Это дорого. Полная реплика.",
            )
        ],
    )


def with_findings(number: int, *findings: dto.Finding) -> m.DialogueFacts:
    return replace(
        visit(number),
        findings=findings,
        replies=(
            dto.Reply(
                id="r1", role=dto.ReplyRole.VISITOR, text="Это дорого. Полная реплика."
            ),
        ),
        analysis_completed=True,
    )


def quality(
    number: int,
    *statuses: dto.ChecklistStatus,
    version: str = "v1",
) -> m.QualityObservation:
    return m.QualityObservation(
        dialogue_id=str(number),
        rubric_version=version,
        items=tuple(
            dto.ChecklistItem(
                id=str(i),
                rubric_version=version,
                label=f"Пункт {i}",
                status=status,
                evidence=[],
            )
            for i, status in enumerate(statuses)
        ),
        snapshot_rules_confirmed=True,
        checklist_completed_count=sum(
            status == dto.ChecklistStatus.MET for status in statuses
        ),
    )


def overview(inputs: m.ReportInputs, as_of: datetime = NOW) -> dto.Overview:
    return build_overview(SCOPE, PERIOD, as_of, inputs)


class SalesTests(unittest.TestCase):
    def sample(self) -> m.ReportInputs:
        dialogues = tuple(
            replace(
                visit(i, outcome=dto.Outcome.APPLICATION_CREATED),
                external_application_id=f"a{i}",
            )
            if i <= 3
            else replace(visit(i), reason_code="price")
            for i in range(1, 21)
        ) + tuple(
            visit(
                i,
                client=dto.ClientType.EXISTING,
                outcome=dto.Outcome.CONTRACT_TERMINATION,
            )
            for i in (21, 22)
        )
        return m.ReportInputs(
            dialogues=dialogues,
            applications=tuple(
                m.ApplicationEvent(f"a{i}", START + timedelta(hours=2), str(i))
                for i in range(1, 4)
            ),
            activations=tuple(
                m.ActivationEvent(f"a{i}", START + timedelta(hours=3), f"on{i}")
                for i in (1, 2)
            ),
            disconnections=(
                m.DisconnectionEvent(
                    "sub1", "21", START + timedelta(hours=4), "off1", "price"
                ),
                m.DisconnectionEvent(
                    "sub1", "22", START + timedelta(hours=5), "off2", "service_quality"
                ),
            ),
        )

    def test_full_20_3_2_and_two_requests_one_disconnection(self) -> None:
        result = overview(self.sample())
        self.assertEqual(result.sales.new_visits.value, 20)
        self.assertEqual(result.sales.applications.value, 3)
        self.assertEqual(result.sales.connected.value, 2)
        self.assertEqual(result.sales.visit_to_application.value, 0.15)
        self.assertEqual(result.sales.application_to_connection.value, 2 / 3)
        self.assertEqual(result.losses.without_application.value, 17)
        self.assertEqual(result.losses.disconnected.value, 1)
        for column in ("without_application", "disconnected"):
            self.assertEqual(
                sum(getattr(row, column).value for row in result.losses.rows),
                getattr(result.losses, column).value,
            )
        self.assertEqual(result.source, "demo")
        self.assertEqual(
            dto.Overview.model_validate_json(result.model_dump_json()), result
        )

    def test_billing_unavailable_preserves_17_losses(self) -> None:
        inputs = replace(
            self.sample(),
            disconnection_source=m.SourceState(
                dto.Coverage.UNAVAILABLE, "billing_offline"
            ),
        )
        result = overview(inputs)
        self.assertEqual(result.losses.without_application.value, 17)
        self.assertIsNone(result.losses.disconnected.value)
        self.assertEqual(result.losses.disconnected.reason_code, "billing_offline")
        self.assertTrue(
            all(row.disconnected.value is None for row in result.losses.rows)
        )
        self.assertEqual(
            len(
                build_loss_evidence(
                    PERIOD, NOW, inputs, kind=dto.LossKind.WITHOUT_APPLICATION
                ).items
            ),
            17,
        )
        self.assertEqual(
            build_loss_evidence(
                PERIOD, NOW, inputs, kind=dto.LossKind.DISCONNECTED
            ).items,
            [],
        )

    def test_activation_later_than_period_is_retained_but_as_of_limited(self) -> None:
        inputs = m.ReportInputs(
            dialogues=(visit(1),),
            applications=(m.ApplicationEvent("app", NOW + timedelta(days=1), "1"),),
            activations=(m.ActivationEvent("app", NOW + timedelta(days=2), "on"),),
        )
        self.assertEqual(overview(inputs).sales.applications.value, 0)
        middle = overview(inputs, NOW + timedelta(days=1))
        self.assertEqual(middle.sales.applications.value, 1)
        self.assertEqual(middle.losses.without_application.value, 0)
        self.assertEqual(middle.sales.connected.value, 0)
        late = overview(inputs, NOW + timedelta(days=2))
        self.assertEqual(late.sales.connected.value, 1)
        self.assertEqual(late.sales.application_to_connection.value, 1)

    def test_deduplicated_applications_ambiguous_then_explicit_origin(self) -> None:
        inputs = m.ReportInputs(
            dialogues=tuple(
                replace(visit(i), external_application_id="shared") for i in (1, 2)
            ),
            applications=(m.ApplicationEvent("shared", START + timedelta(hours=2)),)
            * 2,
        )
        result = overview(inputs)
        self.assertEqual(result.sales.applications.value, 0)
        self.assertEqual(result.sales.coverage.unattributed_applications, 1)
        self.assertIsNone(result.sales.visit_to_application.value)
        fixed = replace(
            inputs,
            applications=inputs.applications
            + (m.ApplicationEvent("shared", START + timedelta(hours=2), "2"),),
        )
        result = overview(fixed)
        self.assertEqual(result.sales.applications.value, 1)
        self.assertEqual(result.sales.visit_to_application.value, 0.5)
        self.assertEqual(result.losses.without_application.value, 1)

    def test_multiple_applications_use_visits_not_apps_as_conversion_numerator(
        self,
    ) -> None:
        inputs = m.ReportInputs(
            dialogues=(visit(1), visit(2)),
            applications=tuple(
                m.ApplicationEvent(code, START + timedelta(hours=2), "1")
                for code in ("a", "b")
            ),
            activations=(m.ActivationEvent("a", START + timedelta(hours=3), "on"),) * 2,
        )
        result = overview(inputs)
        self.assertEqual(result.sales.applications.value, 2)
        self.assertEqual(result.sales.visit_to_application.numerator, 1)
        self.assertEqual(result.sales.visit_to_application.value, 0.5)
        self.assertEqual(result.sales.application_to_connection.value, 0.5)

    def test_verified_id_needs_registration_time_only_for_as_of_completeness(
        self,
    ) -> None:
        d = replace(visit(1), external_application_id="a")
        inputs = m.ReportInputs(dialogues=(d,))
        undated = overview(inputs)
        self.assertEqual(undated.sales.applications.value, 0)
        self.assertEqual(undated.sales.applications.coverage, dto.Coverage.PARTIAL)
        self.assertEqual(
            undated.sales.applications.reason_code, "missing_application_registered_at"
        )
        self.assertIsNone(undated.sales.visit_to_application.value)
        self.assertEqual(undated.losses.without_application.value, 0)
        self.assertEqual(build_loss_evidence(PERIOD, NOW, inputs).items, [])
        created = overview(
            replace(
                inputs, dialogues=(replace(d, outcome=dto.Outcome.APPLICATION_CREATED),)
            )
        )
        self.assertEqual(created.sales.applications.coverage, dto.Coverage.PARTIAL)
        self.assertEqual(created.sales.coverage.applications_without_external_id, 0)
        inputs = replace(
            inputs, applications=(m.ApplicationEvent("a", START + timedelta(hours=2)),)
        )
        self.assertEqual(overview(inputs).sales.applications.value, 1)
        self.assertEqual(
            overview(inputs).sales.applications.coverage, dto.Coverage.COMPLETE
        )
        existing = replace(
            inputs, dialogues=(replace(d, client_type=dto.ClientType.EXISTING),)
        )
        self.assertEqual(overview(existing).sales.applications.value, 0)
        self.assertEqual(overview(existing).sales.coverage.unattributed_applications, 1)

    def test_r1_reviewer_reproduction_verified_id_without_event(self) -> None:
        # Recreate the independent review's inputs without fixture helpers.
        period = moscow_period(date(2026, 11, 28))
        as_of = datetime(2026, 11, 28, 18, tzinfo=timezone.utc)
        dialogue = m.DialogueFacts(
            "1",
            datetime(2026, 11, 28, 10, tzinfo=timezone.utc),
            dto.ClientType.NEW,
            dto.Outcome.APPLICATION_DECLINED,
            external_application_id="confirmed-app-1",
        )
        inputs = m.ReportInputs(dialogues=(dialogue,))
        result = build_overview(
            dto.Scope(kind=dto.ScopeKind.LOCATION, id="1"), period, as_of, inputs
        )
        self.assertEqual(result.sales.new_visits.value, 1)
        self.assertEqual(result.sales.new_visits.coverage, dto.Coverage.COMPLETE)
        self.assertEqual(result.sales.applications.value, 0)  # dated lower bound
        self.assertEqual(result.sales.applications.coverage, dto.Coverage.PARTIAL)
        self.assertEqual(
            result.sales.applications.reason_code, "missing_application_registered_at"
        )
        self.assertIsNone(result.sales.visit_to_application.value)
        self.assertIsNone(result.sales.application_to_connection.value)
        self.assertEqual(result.losses.without_application.value, 0)
        self.assertEqual(
            result.losses.without_application.coverage, dto.Coverage.PARTIAL
        )
        self.assertEqual(build_loss_evidence(period, as_of, inputs).items, [])
        self.assertEqual(
            build_loss_evidence(
                period, as_of, inputs, kind=dto.LossKind.WITHOUT_APPLICATION
            ).coverage,
            dto.Coverage.PARTIAL,
        )
        selection = m.attribute_applications((dialogue,), (), as_of)
        self.assertEqual(selection.missing_registration_ids, {"confirmed-app-1"})
        self.assertEqual(selection.temporally_unresolved_visits, {"1"})
        self.assertEqual(selection.unattributed, 0)

    def test_undated_verified_identity_does_not_hide_other_confirmed_records(
        self,
    ) -> None:
        inputs = m.ReportInputs(
            dialogues=(
                replace(visit(1), external_application_id="undated"),
                replace(visit(2), external_application_id="dated"),
                visit(3),
            ),
            applications=(m.ApplicationEvent("dated", NOW, "2"),),
        )
        result = overview(inputs)
        self.assertEqual(result.sales.applications.value, 1)
        self.assertEqual(result.sales.applications.coverage, dto.Coverage.PARTIAL)
        self.assertEqual(result.sales.visit_to_application.numerator, 1)
        self.assertEqual(result.sales.visit_to_application.denominator, 3)
        self.assertIsNone(result.sales.visit_to_application.value)
        self.assertEqual(result.losses.without_application.value, 1)
        evidence = build_loss_evidence(
            PERIOD, NOW, inputs, kind=dto.LossKind.WITHOUT_APPLICATION
        )
        self.assertEqual([item.dialogue_id for item in evidence.items], ["3"])
        self.assertEqual(result.losses.rows[0].without_application.value, 1)

    def test_speech_and_created_outcome_do_not_supply_verified_source_id(self) -> None:
        for outcome in (
            dto.Outcome.APPLICATION_CREATED,
            dto.Outcome.APPLICATION_DECLINED,
        ):
            dialogue = replace(
                visit(1, outcome=outcome),
                replies=(
                    dto.Reply(
                        id="r1",
                        role=dto.ReplyRole.VISITOR,
                        text="Говорю номер заявки confirmed-app-1.",
                    ),
                ),
            )
            result = overview(m.ReportInputs(dialogues=(dialogue,)))
            self.assertEqual(result.sales.applications.value, 0)
            self.assertEqual(result.sales.applications.coverage, dto.Coverage.COMPLETE)
            self.assertEqual(
                result.sales.coverage.applications_without_external_id,
                int(outcome == dto.Outcome.APPLICATION_CREATED),
            )

    def test_known_future_registration_never_uses_timeless_id_fallback(self) -> None:
        future = NOW + timedelta(days=1)
        inputs = m.ReportInputs(
            dialogues=(replace(visit(1), external_application_id="verified"),),
            applications=(m.ApplicationEvent("verified", future, "1"),),
        )
        early = overview(inputs)
        self.assertEqual(early.sales.applications.value, 0)
        self.assertEqual(early.sales.applications.coverage, dto.Coverage.COMPLETE)
        self.assertEqual(early.losses.without_application.value, 1)
        self.assertEqual(len(build_loss_evidence(PERIOD, NOW, inputs).items), 1)
        late = overview(inputs, future)
        self.assertEqual(late.sales.applications.value, 1)
        self.assertEqual(late.sales.visit_to_application.value, 1)
        self.assertEqual(late.losses.without_application.value, 0)
        self.assertEqual(build_loss_evidence(PERIOD, future, inputs).items, [])
        # A timestamp for a different ID says nothing about this verified ID.
        unrelated = replace(
            inputs, applications=(m.ApplicationEvent("other", future, "999"),)
        )
        unresolved = overview(unrelated)
        self.assertEqual(unresolved.sales.applications.coverage, dto.Coverage.PARTIAL)
        self.assertEqual(unresolved.losses.without_application.value, 0)

    def test_undated_ambiguous_identity_dedupes_and_excludes_uncertain_losses(
        self,
    ) -> None:
        dialogues = tuple(
            replace(visit(i), external_application_id="shared") for i in (1, 2)
        )
        inputs = m.ReportInputs(dialogues=dialogues + dialogues)
        result = overview(inputs)
        self.assertEqual(result.sales.new_visits.value, 2)
        self.assertEqual(result.sales.applications.value, 0)
        self.assertEqual(result.sales.applications.coverage, dto.Coverage.PARTIAL)
        self.assertEqual(result.sales.coverage.unattributed_applications, 1)
        self.assertEqual(result.losses.without_application.value, 0)
        self.assertEqual(build_loss_evidence(PERIOD, NOW, inputs).items, [])
        selection = m.attribute_applications(dialogues, (), NOW)
        self.assertEqual(selection.missing_registration_ids, {"shared"})
        self.assertEqual(selection.temporally_unresolved_visits, {"1", "2"})
        # Explicit timed origin resolves both identity and temporal coverage.
        inputs = replace(
            inputs, applications=(m.ApplicationEvent("shared", NOW, "2"),) * 2
        )
        fixed = overview(inputs)
        self.assertEqual(fixed.sales.applications.value, 1)
        self.assertEqual(fixed.sales.applications.coverage, dto.Coverage.COMPLETE)
        self.assertEqual(fixed.sales.visit_to_application.value, 0.5)
        self.assertEqual(fixed.losses.without_application.value, 1)

    def test_single_verified_identity_is_not_doubled_by_source_or_event_copies(
        self,
    ) -> None:
        d = replace(visit(1), external_application_id="verified")
        inputs = m.ReportInputs(dialogues=(d, d))
        selection = m.attribute_applications((d,), (), NOW)
        self.assertEqual(selection.missing_registration_ids, {"verified"})
        self.assertEqual(selection.unattributed, 0)
        self.assertEqual(overview(inputs).sales.new_visits.value, 1)
        inputs = replace(
            inputs, applications=(m.ApplicationEvent("verified", NOW, "1"),) * 3
        )
        result = overview(inputs)
        self.assertEqual(result.sales.applications.value, 1)
        self.assertEqual(result.sales.visit_to_application.value, 1)
        self.assertEqual(result.sales.coverage.unattributed_applications, 0)
        self.assertEqual(result.sales.applications.coverage, dto.Coverage.COMPLETE)

    def test_invalid_early_empty_anonymous_and_conflicting_origin_are_not_counted(
        self,
    ) -> None:
        inputs = m.ReportInputs(
            dialogues=(replace(visit(1), external_application_id="a"), visit(2)),
            applications=(
                m.ApplicationEvent("a", START, "1"),
                m.ApplicationEvent("", NOW, "1"),
                m.ApplicationEvent("anonymous", NOW),
                m.ApplicationEvent("conflict", NOW, "1"),
                m.ApplicationEvent("conflict", NOW, "2"),
            ),
        )
        result = overview(inputs)
        self.assertEqual(result.sales.applications.value, 0)
        self.assertEqual(result.sales.coverage.unattributed_applications, 4)
        self.assertIsNone(result.sales.visit_to_application.value)

    def test_outside_origin_cannot_fall_back_to_inside_id(self) -> None:
        inputs = m.ReportInputs(
            dialogues=(replace(visit(1), external_application_id="a"),),
            applications=(
                m.ApplicationEvent("a", NOW, "999"),
                m.ApplicationEvent("outside", NOW, "998"),
            ),
        )
        result = overview(inputs)
        self.assertEqual(result.sales.applications.value, 0)
        self.assertEqual(result.sales.coverage.unattributed_applications, 1)

    def test_duplicate_id_outside_period_still_prevents_ambiguous_fallback(
        self,
    ) -> None:
        inputs = m.ReportInputs(
            dialogues=(
                replace(visit(1), external_application_id="a"),
                replace(
                    visit(2),
                    external_application_id="a",
                    occurred_at=START - timedelta(days=1),
                ),
                replace(
                    visit(3),
                    external_application_id="other",
                    occurred_at=START - timedelta(days=1),
                ),
            ),
            applications=(
                m.ApplicationEvent("a", NOW),
                m.ApplicationEvent("other", NOW),
            ),
        )
        result = overview(inputs)
        self.assertEqual(result.sales.new_visits.value, 1)
        self.assertEqual(result.sales.applications.value, 0)
        self.assertEqual(result.sales.coverage.unattributed_applications, 1)

    def test_late_disconnection_uses_origin_cohort_and_evidence_matches(self) -> None:
        late = NOW + timedelta(days=2)
        inputs = m.ReportInputs(
            dialogues=(visit(1), replace(visit(2), occurred_at=PERIOD.end)),
            disconnections=(
                m.DisconnectionEvent("sub1", "1", late, "off1", "price"),
                m.DisconnectionEvent("sub2", "2", late, "off2", "price"),
            ),
        )
        self.assertEqual(overview(inputs).losses.disconnected.value, 0)
        self.assertEqual(overview(inputs, late).losses.disconnected.value, 1)
        evidence = build_loss_evidence(
            PERIOD, late, inputs, kind=dto.LossKind.DISCONNECTED
        )
        self.assertEqual([item.dialogue_id for item in evidence.items], ["1"])
        self.assertEqual(evidence.items[0].event_at, late)

    def test_unknown_type_makes_base_partial_without_inference(self) -> None:
        inputs = m.ReportInputs(
            dialogues=(
                visit(1),
                visit(
                    2,
                    client=dto.ClientType.UNKNOWN,
                    outcome=dto.Outcome.APPLICATION_CREATED,
                ),
            ),
            applications=(m.ApplicationEvent("a", NOW, "2"),),
        )
        result = overview(inputs)
        self.assertEqual(result.sales.new_visits.value, 1)
        self.assertEqual(result.sales.new_visits.coverage, dto.Coverage.PARTIAL)
        self.assertEqual(result.sales.coverage.unknown_client_type, 1)
        self.assertIsNone(result.sales.visit_to_application.value)
        self.assertIsNone(result.sales.application_to_connection.value)

    def test_other_undetermined_and_created_without_id_are_not_losses(self) -> None:
        inputs = m.ReportInputs(
            dialogues=tuple(
                visit(i, outcome=outcome)
                for i, outcome in enumerate(
                    (
                        dto.Outcome.OTHER,
                        dto.Outcome.UNDETERMINED,
                        dto.Outcome.APPLICATION_CREATED,
                    ),
                    1,
                )
            )
        )
        result = overview(inputs)
        self.assertEqual(result.losses.without_application.value, 0)
        self.assertEqual(result.sales.coverage.unknown_outcome, 2)
        self.assertEqual(result.sales.coverage.applications_without_external_id, 1)

    def test_zero_complete_partial_and_unavailable(self) -> None:
        result = overview(m.ReportInputs())
        self.assertEqual(result.sales.applications.value, 0)
        self.assertIsNone(result.sales.visit_to_application.value)
        self.assertEqual(result.sales.visit_to_application.denominator, 0)
        self.assertEqual(result.sales.visit_to_application.reason_code, "zero_base")
        inputs = replace(
            self.sample(),
            application_source=m.SourceState(dto.Coverage.PARTIAL, "crm_partial"),
        )
        result = overview(inputs)
        self.assertEqual(result.sales.applications.value, 3)
        self.assertIsNone(result.sales.visit_to_application.value)
        self.assertEqual(result.sales.visit_to_application.numerator, 3)
        self.assertEqual(result.sales.visit_to_application.reason_code, "crm_partial")
        inputs = replace(
            inputs, application_source=m.SourceState(dto.Coverage.UNAVAILABLE)
        )
        result = overview(inputs)
        self.assertIsNone(result.sales.applications.value)
        self.assertIsNone(result.losses.without_application.value)
        self.assertIsNone(result.sales.visit_to_application.numerator)
        self.assertIsNone(result.sales.visit_to_application.denominator)

    def test_activation_source_partial_or_unavailable_only_limits_its_stage(
        self,
    ) -> None:
        for coverage in (dto.Coverage.PARTIAL, dto.Coverage.UNAVAILABLE):
            result = overview(
                replace(self.sample(), activation_source=m.SourceState(coverage))
            )
            self.assertEqual(result.sales.visit_to_application.value, 0.15)
            self.assertIsNone(result.sales.application_to_connection.value)
            self.assertEqual(
                result.sales.connected.value,
                2 if coverage == dto.Coverage.PARTIAL else None,
            )

    def test_unavailable_dialogue_source_cannot_expose_loss_evidence(self) -> None:
        inputs = replace(
            self.sample(), dialogue_source=m.SourceState(dto.Coverage.UNAVAILABLE)
        )
        result = overview(inputs)
        self.assertIsNone(result.sales.new_visits.value)
        self.assertIsNone(result.losses.disconnected.value)
        self.assertEqual(build_loss_evidence(PERIOD, NOW, inputs).items, [])

    def test_unique_dialogues_and_conflicting_duplicates(self) -> None:
        self.assertEqual(
            overview(
                m.ReportInputs(dialogues=(visit(1), visit(1)))
            ).sales.new_visits.value,
            1,
        )
        with self.assertRaises(ValueError):
            overview(
                m.ReportInputs(
                    dialogues=(visit(1), replace(visit(1), reason_code="price"))
                )
            )

    def test_disconnection_invalid_and_future_events_are_excluded(self) -> None:
        inputs = m.ReportInputs(
            dialogues=(visit(1, outcome=dto.Outcome.CONTRACT_TERMINATION),),
            disconnections=(
                m.DisconnectionEvent("", "1", NOW, "empty"),
                m.DisconnectionEvent("sub2", "1", START, "early"),
                m.DisconnectionEvent("sub3", "99", NOW, "outside"),
                m.DisconnectionEvent("sub4", "1", NOW + timedelta(seconds=1), "future"),
                m.DisconnectionEvent("sub5", "1", NOW, ""),
            ),
        )
        self.assertEqual(overview(inputs).losses.disconnected.value, 0)
        self.assertEqual(
            overview(inputs, NOW + timedelta(seconds=1)).losses.disconnected.value, 1
        )


class QualityTests(unittest.TestCase):
    def test_met_partial_missed_and_exclusions(self) -> None:
        result = m.calculate_quality(
            (
                quality(
                    1,
                    dto.ChecklistStatus.MET,
                    dto.ChecklistStatus.PARTIAL,
                    dto.ChecklistStatus.MISSED,
                    dto.ChecklistStatus.UNVERIFIABLE,
                    dto.ChecklistStatus.NOT_APPLICABLE,
                ),
                quality(2, dto.ChecklistStatus.MET),
            )
        )
        self.assertEqual(
            (result.met, result.evaluated, result.reviewed_dialogs), (2, 4, 2)
        )
        self.assertEqual(result.ratio, 0.5)

    def test_incomplete_analysis_is_not_accepted(self) -> None:
        result = m.calculate_quality(
            (replace(quality(1, dto.ChecklistStatus.MET), analysis_completed=False),)
        )
        self.assertEqual(result.reviewed_dialogs, 0)
        self.assertEqual(result.evaluated, 0)
        self.assertIsNone(result.ratio)

    def test_met_count_mismatch_is_an_error(self) -> None:
        with self.assertRaisesRegex(ValueError, "completed_count"):
            m.calculate_quality(
                (
                    replace(
                        quality(1, dto.ChecklistStatus.MET), checklist_completed_count=0
                    ),
                )
            )

    def test_duplicate_dialogue_criterion_and_version_violation(self) -> None:
        observation = quality(1, dto.ChecklistStatus.MET)
        for observations in (
            (observation, observation),
            (replace(observation, items=observation.items * 2),),
            (replace(observation, rubric_version="wrong"),),
        ):
            with self.assertRaises(ValueError):
                m.calculate_quality(observations)

    def test_unknown_rule_and_zero_evaluated(self) -> None:
        result = m.calculate_quality(
            (
                replace(
                    quality(1, dto.ChecklistStatus.MET), snapshot_rules_confirmed=False
                ),
            )
        )
        self.assertEqual(result.reason_code, "unknown_rubric_rule")
        self.assertIsNone(result.ratio)
        self.assertEqual(result.reviewed_dialogs, 0)
        zero = m.calculate_quality((quality(1, dto.ChecklistStatus.UNVERIFIABLE),))
        self.assertEqual(zero.evaluated, 0)
        self.assertIsNone(zero.ratio)

    def test_mixed_rubrics_require_explicit_complete_mapping(self) -> None:
        observations = (
            quality(1, dto.ChecklistStatus.MET),
            quality(2, dto.ChecklistStatus.PARTIAL, version="v2"),
        )
        result = m.calculate_quality(observations)
        self.assertIsNone(result.ratio)
        self.assertEqual(result.reason_code, "incompatible_rubrics")
        self.assertEqual(len(result.criteria), 2)
        mapping = (
            m.CriterionMapping("v1", "0", "ask"),
            m.CriterionMapping("v2", "0", "ask"),
        )
        self.assertEqual(m.calculate_quality(observations, mapping).ratio, 0.5)
        self.assertIsNone(m.calculate_quality(observations, mapping[:1]).ratio)

    def test_invalid_mapping_cannot_double_count_a_canonical_criterion(self) -> None:
        observations = (quality(1, dto.ChecklistStatus.MET, dto.ChecklistStatus.MET),)
        for mapping in (
            (m.CriterionMapping("v1", "0", "x"),) * 2,
            (m.CriterionMapping("v1", "0", "x"), m.CriterionMapping("v1", "1", "x")),
        ):
            with self.assertRaises(ValueError):
                m.calculate_quality(observations, mapping)


class FocusAndEvidenceTests(unittest.TestCase):
    def test_frequency_precedes_related_loss_tiebreak(self) -> None:
        dialogues = (
            with_findings(1, finding("b", action="Частая проблема.")),
            with_findings(2, finding("b", action="Частая проблема.")),
            with_findings(3, finding("a", action="Редкая проблема.")),
        )
        focus = m.calculate_focus(dialogues, frozenset({"3"}))
        assert focus is not None
        self.assertEqual(focus.action, "Частая проблема.")
        self.assertEqual(focus.affected_dialogues, 2)

    def test_focus_frequency_dedup_and_unverified_full_quote(self) -> None:
        dialogues = (
            with_findings(1, finding("ask"), finding("ask"), finding("other")),
            with_findings(2, finding("ask")),
            with_findings(3, finding("other")),
        )
        focus = m.calculate_focus(dialogues, frozenset())
        assert focus is not None
        self.assertEqual((focus.affected_dialogues, focus.base_dialogues), (2, 3))
        self.assertEqual([e.dialogue_id for e in focus.evidence], ["1", "2"])
        self.assertTrue(
            all(
                e.verification_state == dto.VerificationState.UNVERIFIED
                for e in focus.evidence
            )
        )
        assert focus.evidence[0].quote is not None
        self.assertEqual(
            focus.evidence[0].quote.text, dialogues[0].findings[0].evidence[0].text
        )

    def test_focus_ties_use_related_losses_then_stable_code(self) -> None:
        dialogues = (
            with_findings(1, finding("a", action="Действие A.")),
            with_findings(2, finding("b", action="Действие B.")),
        )
        focus = m.calculate_focus(dialogues, frozenset({"2"}))
        assert focus is not None
        self.assertEqual(focus.action, "Действие B.")
        focus = m.calculate_focus(dialogues, frozenset())
        assert focus is not None
        self.assertEqual(focus.action, "Действие A.")

    def test_no_invented_action_no_client_problem_no_incomplete_analysis(self) -> None:
        for dialogue in (
            with_findings(1, finding(action=None)),
            with_findings(1, finding(client_problem=True)),
            replace(with_findings(1, finding()), analysis_completed=False),
        ):
            self.assertIsNone(m.calculate_focus((dialogue,), frozenset()))

    def test_absence_finding_has_text_basis_not_fake_quote(self) -> None:
        absent = finding().model_copy(
            update={
                "evidence_basis": dto.EvidenceBasis.ABSENCE_IN_TRANSCRIPT,
                "evidence": [],
            }
        )
        d = replace(
            visit(1),
            findings=(absent,),
            analysis_completed=True,
            source_coverage=dto.SourceCoverage.COMPLETE,
        )
        focus = m.calculate_focus((d,), frozenset())
        assert focus is not None
        self.assertIsNone(focus.evidence[0].quote)
        with self.assertRaises(ValueError):
            replace(d, source_coverage=dto.SourceCoverage.EXCERPT)

    def test_exact_evidence_and_reason_kind_filter_agree_with_counts(self) -> None:
        dialogue = replace(
            with_findings(1, finding(client_problem=True)), reason_code="price"
        )
        inputs = m.ReportInputs(
            dialogues=(dialogue, replace(dialogue, id="2", occurred_at=PERIOD.end)),
            disconnections=(m.DisconnectionEvent("sub", "1", NOW, "off", "price"),),
        )
        evidence = build_loss_evidence(
            PERIOD,
            NOW,
            inputs,
            reason_code="price",
            kind=dto.LossKind.WITHOUT_APPLICATION,
        )
        self.assertEqual(len(evidence.items), 1)
        item = evidence.items[0]
        self.assertEqual(item.dialogue_id, "1")
        self.assertEqual(item.reason_source, dto.ReasonSource.ANALYSIS)
        assert item.quote is not None
        self.assertEqual(item.quote.text, dialogue.findings[0].evidence[0].text)
        self.assertEqual(
            overview(inputs).losses.rows[0].without_application.value,
            len(evidence.items),
        )
        disconnected = build_loss_evidence(
            PERIOD, NOW, inputs, kind=dto.LossKind.DISCONNECTED
        )
        self.assertEqual(disconnected.items[0].reason_source, dto.ReasonSource.BILLING)
        self.assertEqual(disconnected.items[0].event_at, NOW)
        self.assertEqual(
            build_loss_evidence(PERIOD, NOW, inputs, reason_code="not_present").items,
            [],
        )

    def test_wrong_visit_substring_and_wrong_role_are_rejected(self) -> None:
        d = with_findings(1, finding())
        for replies in (
            (),
            (dto.Reply(id="r1", role=dto.ReplyRole.VISITOR, text="Это дорого."),),
            (
                dto.Reply(
                    id="r1",
                    role=dto.ReplyRole.MANAGER,
                    text="Это дорого. Полная реплика.",
                ),
            ),
        ):
            with self.assertRaises(ValueError):
                replace(d, replies=replies)

    def test_primary_topics_use_declared_then_catalog_priority(self) -> None:
        d = replace(
            with_findings(
                1,
                finding(client_problem=True, title="Расчёты и оплата"),
                finding(client_problem=True, title="Расторжение"),
            ),
            client_type=dto.ClientType.EXISTING,
        )
        self.assertEqual(
            overview(m.ReportInputs(dialogues=(d,)))
            .existing_client_topics.rows[0]
            .topic_code,
            "termination_request",
        )
        d = replace(d, topic_code="billing")
        self.assertEqual(
            overview(m.ReportInputs(dialogues=(d, d)))
            .existing_client_topics.rows[0]
            .count.value,
            1,
        )
        self.assertEqual(
            overview(m.ReportInputs(dialogues=(d,)))
            .existing_client_topics.rows[0]
            .topic_code,
            "billing",
        )

    def test_unknown_reason_and_topic_have_stable_codes(self) -> None:
        inputs = m.ReportInputs(
            dialogues=(
                replace(
                    with_findings(
                        1, finding(client_problem=True, title="Нет кода в справочнике")
                    ),
                    reason_code="invented",
                ),
                visit(2, client=dto.ClientType.EXISTING),
            )
        )
        result = overview(inputs)
        self.assertEqual(result.losses.rows[0].reason_code, "unknown")
        self.assertEqual(result.existing_client_topics.rows[0].topic_code, "unknown")
        evidence = build_loss_evidence(PERIOD, NOW, inputs)
        self.assertEqual(evidence.items[0].reason_source, dto.ReasonSource.UNKNOWN)
        assert evidence.items[0].quote is not None
        self.assertEqual(evidence.items[0].quote.text, "Это дорого. Полная реплика.")


class TimeAndBoundaryTests(unittest.TestCase):
    def test_half_open_moscow_and_as_of_filter_quality_and_focus_too(self) -> None:
        self.assertEqual(PERIOD.start, START)
        self.assertEqual(PERIOD.end, NOW)
        inputs = m.ReportInputs(
            dialogues=(
                replace(with_findings(1, finding()), occurred_at=START),
                replace(with_findings(2, finding()), occurred_at=NOW),
                replace(
                    with_findings(3, finding()),
                    occurred_at=START - timedelta(microseconds=1),
                ),
                replace(
                    with_findings(4, finding()), occurred_at=START + timedelta(hours=10)
                ),
            ),
            quality=tuple(quality(i, dto.ChecklistStatus.MET) for i in range(1, 5)),
        )
        result = overview(inputs, START + timedelta(hours=2))
        self.assertEqual(result.sales.new_visits.value, 1)
        self.assertEqual(result.quality.reviewed_dialogs, 1)
        assert result.focus is not None
        self.assertEqual(result.focus.base_dialogues, 1)
        self.assertEqual(
            [
                e.dialogue_id
                for e in build_loss_evidence(
                    PERIOD, START + timedelta(hours=2), inputs
                ).items
            ],
            ["1"],
        )

    def test_non_utc_or_naive_timestamps_are_rejected(self) -> None:
        for value in (
            datetime(2026, 11, 28),
            START.astimezone(timezone(timedelta(hours=3))),
        ):
            with self.assertRaises(ValueError):
                overview(m.ReportInputs(), value)
            with self.assertRaises(ValueError):
                replace(visit(1), occurred_at=value)

    def test_pure_deterministic_outputs_and_immutable_records(self) -> None:
        inputs = m.ReportInputs(dialogues=(visit(1),))
        first = overview(inputs)
        self.assertEqual(first, overview(inputs))
        first.losses.rows.clear()
        self.assertEqual(len(overview(inputs).losses.rows), 1)
        with self.assertRaises(FrozenInstanceError):
            setattr(inputs.dialogues[0], "id", "2")
        with self.assertRaises(ValueError):
            moscow_period(date(2026, 11, 29), date(2026, 11, 28))

    def test_mutating_source_dtos_cannot_change_frozen_input_snapshot(self) -> None:
        source = finding()
        d = with_findings(1, source)
        source.recommendation = "Другой текст."
        source.evidence[0].text = "Подменённая реплика."
        focus = m.calculate_focus((d,), frozenset())
        assert focus is not None and focus.evidence[0].quote is not None
        self.assertEqual(focus.action, "Задайте уточняющий вопрос.")
        self.assertEqual(focus.evidence[0].quote.text, "Это дорого. Полная реплика.")
        source_item = dto.ChecklistItem(
            id="ask",
            rubric_version="v1",
            label="Вопрос",
            status=dto.ChecklistStatus.MET,
            evidence=[],
        )
        observation = m.QualityObservation("1", "v1", (source_item,), True, 1)
        source_item.status = dto.ChecklistStatus.MISSED
        self.assertEqual(m.calculate_quality((observation,)).met, 1)


if __name__ == "__main__":
    unittest.main()
