"""Stable consumer payloads and evidence projection."""

from typing import Any, Literal, Self

from .contracts import ChecklistItem, Contract, ReplyId, VisitResultEnvelope


class VisitFacts(Contract):
    application_state: Literal[
        "submitted_reported", "not_submitted_in_visit", "unknown"
    ]
    application_evidence_ids: list[ReplyId]
    application_reference: str | None
    visitor_intent: Literal[
        "agreed", "considering", "declined", "information_only", "unknown"
    ]
    visitor_intent_evidence_ids: list[ReplyId]
    provider_state: Literal[
        "available_reported",
        "unavailable_reported",
        "restriction_reported",
        "check_needed",
        "unknown",
    ]
    provider_evidence_ids: list[ReplyId]
    requires_review: bool
    contract_termination_state: Literal["requested", "completed_reported"] | None = None


FlagReason = Literal[
    "visit_needs_review",
    "coverage_incomplete",
    "opportunity_not_located",
    "opportunity_requires_semantic_verification",
]


class CoachingFlag(Contract):
    criterion_id: str
    reported_status: Literal["missed"]
    coaching_state: Literal["unverified"]
    reason: FlagReason
    evidence_ids: list[ReplyId]


class DisplayItem(ChecklistItem):
    coaching_state: Literal["unverified"] | None = None
    quality_reason: FlagReason | None = None


class TxtAnalysis(Contract):
    schema_version: Literal["skynet.txt-analysis.v1", "skynet.txt-analysis.v2"]
    category: Literal["green", "gray", "red"] | None = None
    checklist_completed_count: int | None = None
    source_coverage: Literal["complete", "excerpt", "unknown"]
    result: VisitResultEnvelope
    visit_facts: VisitFacts
    checklist_for_display: list[DisplayItem]
    coaching_flags: list[CoachingFlag]
    audit: dict[str, Any]

    @classmethod
    def from_payload(cls, data: dict) -> Self:
        card = VisitResultEnvelope.from_payload(data["result"])
        normalized = card.model_dump(mode="json")
        view, flags = project_checklist(normalized, data["source_coverage"])
        validated = cls.model_validate({**data, "result": card})
        if (validated.schema_version == "skynet.txt-analysis.v2") != (
            card.schema_version == "skynet.visit-result.v5"
        ):
            raise ValueError(
                "TXT and visit schema versions must match (v1/v4 or v2/v5)"
            )
        if validated.category is not None and card.routing is not None:
            type(card.routing).model_validate(
                card.routing.model_dump(mode="json"),
                context={
                    "transcript": card.transcript,
                    "source_category": validated.category,
                },
            )
        expected_count = (
            normalized.get("checklist_review") or normalized["review"] or {}
        ).get("checklist_completed_count")
        if validated.checklist_completed_count != expected_count:
            raise ValueError("Checklist count must match the validated model response")
        if validated.visit_facts.model_dump(mode="json") != visit_facts(normalized):
            raise ValueError("Visit facts must match the validated consultation")
        expected = [DisplayItem.model_validate(item) for item in view]
        if validated.checklist_for_display != expected or validated.coaching_flags != [
            CoachingFlag.model_validate(flag) for flag in flags
        ]:
            raise ValueError(
                "Displayed checklist and flags must match the validated consultation"
            )
        return validated


def visit_facts(card):
    decision = (card["routing"] or {}).get("decision", {})
    outcome = decision.get("outcome")
    roles = {reply["id"]: reply["role"] for reply in card["transcript"]["replies"]}
    basis = decision.get("evidence_ids", [])
    visitors = [ref for ref in basis if roles[ref] == "visitor"]
    intent = (
        {
            "considering": "considering",
            "declined": "declined",
            "consultation_only": "information_only",
            "agreed_not_submitted": "agreed",
        }.get(outcome, "unknown")
        if visitors
        else "unknown"
    )
    positions = [
        item
        for item in (card["review"] or {}).get("provider_positions", [])
        if item["status"] != "unknown"
    ]
    state, provider_refs = "unknown", []
    if positions:
        order = {ref: index for index, ref in enumerate(roles)}
        latest = max(
            positions,
            key=lambda item: max(
                order[ref] for ref in item["evidence_ids"] if roles[ref] == "manager"
            ),
        )
        state, provider_refs = latest["status"], latest["evidence_ids"]
    elif outcome in {"technical_check", "unavailable_reported"}:
        provider_refs = [ref for ref in basis if roles[ref] == "manager"]
        if provider_refs:
            state = (
                "check_needed"
                if outcome == "technical_check"
                else "unavailable_reported"
            )
    application = {
        "submitted": "submitted_reported",
        "not_submitted": "not_submitted_in_visit",
    }.get(decision.get("status"), "unknown")
    return VisitFacts(
        application_state=application,
        application_evidence_ids=basis if application != "unknown" else [],
        application_reference=decision.get("application_reference"),
        visitor_intent=intent,
        visitor_intent_evidence_ids=visitors if intent != "unknown" else [],
        provider_state=state,
        provider_evidence_ids=provider_refs,
        requires_review=card["status"] == "needs_review",
        contract_termination_state=decision.get("termination_state"),
    ).model_dump(mode="json")


def project_checklist(card, coverage):
    rows, flags = [], []
    for item in (card.get("checklist_review") or card["review"] or {}).get(
        "checklist", []
    ):
        row = dict(item)
        if item["status"] == "missed":
            if card["status"] == "needs_review":
                reason = "visit_needs_review"
            elif coverage != "complete":
                reason = "coverage_incomplete"
            elif not item["evidence_ids"]:
                reason = "opportunity_not_located"
            else:
                reason = "opportunity_requires_semantic_verification"
            flags.append(
                {
                    "criterion_id": item["id"],
                    "reported_status": "missed",
                    "coaching_state": "unverified",
                    "reason": reason,
                    "evidence_ids": item["evidence_ids"],
                }
            )
            row.update(coaching_state="unverified", quality_reason=reason)
            if reason != "opportunity_requires_semantic_verification":
                row["status"] = "unverifiable"
        rows.append(row)
    return rows, flags


def resolve_citations(card: VisitResultEnvelope, evidence_ids: list[str]):
    """Read quote text from this visit only. Unknown IDs fail instead of resolving elsewhere."""
    index = {reply.id: reply for reply in card.transcript.replies}
    return [index[ref] for ref in dict.fromkeys(evidence_ids)]
