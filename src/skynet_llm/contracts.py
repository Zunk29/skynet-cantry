"""Prototype data contracts for exactly one SkyNet consultation."""

from __future__ import annotations

import re
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, model_validator

Text = Annotated[str, Field(min_length=1)]
ReplyId = Annotated[str, Field(pattern=r"^R[0-9]{3,}$")]
Evidence = Annotated[list[ReplyId], Field(min_length=1)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Reply(Contract):
    id: ReplyId
    role: Literal["manager", "visitor", "unknown"]
    text: Text
    start_ms: Annotated[int, Field(ge=0)] | None = None
    end_ms: Annotated[int, Field(ge=0)] | None = None

    @model_validator(mode="after")
    def validate_interval(self) -> Self:
        if (self.start_ms is None) != (self.end_ms is None):
            raise ValueError("Supply both timestamps or neither")
        if (
            self.start_ms is not None
            and self.end_ms is not None
            and self.end_ms <= self.start_ms
        ):
            raise ValueError("The reply must end after it starts")
        return self


class Transcript(Contract):
    replies: Annotated[list[Reply], Field(min_length=1)]

    @model_validator(mode="after")
    def unique_reply_ids(self) -> Self:
        if len({reply.id for reply in self.replies}) != len(self.replies):
            raise ValueError("Reply IDs must be unique")
        return self


def parse_txt(text: str) -> Transcript:
    """Read the agreed prototype TXT format; preserve pipes inside the speech."""
    roles = {"МЕНЕДЖЕР": "manager", "ПОСЕТИТЕЛЬ": "visitor", "НЕИЗВЕСТНО": "unknown"}
    replies = []
    for line_number, line in enumerate(text.lstrip("\ufeff").splitlines(), 1):
        if not line.strip():
            continue
        parts = re.split(r"\s*\|\s*", line.strip(), maxsplit=2)
        if len(parts) != 3 or parts[1] not in roles:
            raise ValueError(f"Unrecognized reply format at line {line_number}")
        reply = {"id": parts[0], "role": roles[parts[1]]}
        timing = re.fullmatch(r"@([0-9]+)-([0-9]+)\s*\|\s*(.*)", parts[2])
        if timing:
            start, end, speech = timing.groups()
            reply.update(start_ms=int(start), end_ms=int(end), text=speech)
        elif parts[2].startswith("@") and "|" in parts[2]:
            raise ValueError(f"Invalid timestamp at line {line_number}")
        else:
            reply["text"] = parts[2]
        replies.append(reply)
    return Transcript.model_validate({"replies": replies})


def validate_refs(ids: list[str], index: dict[str, Reply]) -> None:
    missing = sorted(set(ids).difference(index))
    if missing:
        raise ValueError(
            f"Evidence IDs not found in this consultation: {', '.join(missing)}"
        )


def reply_index(info: ValidationInfo) -> dict[str, Reply]:
    transcript = (info.context or {}).get("transcript")
    if not isinstance(transcript, Transcript):
        raise ValueError("Pass the normalized transcript as validation context")
    return {reply.id: reply for reply in transcript.replies}


class Submitted(Contract):
    status: Literal["submitted"]
    evidence_ids: Evidence
    application_reference: Text | None


class NotSubmitted(Contract):
    status: Literal["not_submitted"]
    outcome: Literal[
        "considering",
        "declined",
        "technical_check",
        "unavailable_reported",
        "consultation_only",
        "agreed_not_submitted",
    ]
    evidence_ids: Evidence


class Unclear(Contract):
    status: Literal["unclear"]
    reason: Literal["missing_ending", "ambiguous", "conflicting", "uncertain_role"]
    evidence_ids: list[ReplyId]


class ContractTermination(Contract):
    status: Literal["contract_termination"]
    termination_state: Literal["requested", "completed_reported"]
    evidence_ids: Evidence


class OffTopicSegment(Contract):
    category: Literal["small_talk", "interruption", "unrelated_topic"]
    summary: Text
    reply_ids: Evidence


class RoutingDecision(Contract):
    off_topic_segments: list[OffTopicSegment]
    decision: Annotated[
        Submitted | NotSubmitted | ContractTermination | Unclear,
        Field(discriminator="status"),
    ]

    @model_validator(mode="after")
    def check_evidence(self, info: ValidationInfo) -> Self:
        index = reply_index(info)
        validate_refs(self.decision.evidence_ids, index)
        source_category = (info.context or {}).get("source_category")
        if not isinstance(self.decision, Unclear) and source_category is not None:
            actual = (
                "green"
                if isinstance(self.decision, Submitted)
                else "red"
                if isinstance(self.decision, ContractTermination)
                or getattr(self.decision, "outcome", None) == "declined"
                else "gray"
            )
            if actual != source_category:
                raise ValueError(
                    "Routing outcome conflicts with the supplied category; use unclear rather than overwrite source"
                )
        order = {reply_id: position for position, reply_id in enumerate(index)}
        seen: set[str] = set()
        for segment in self.off_topic_segments:
            validate_refs(segment.reply_ids, index)
            positions = [order[reply_id] for reply_id in segment.reply_ids]
            if positions != list(range(positions[0], positions[0] + len(positions))):
                raise ValueError("Off-topic reply IDs must be contiguous and ordered")
            if seen.intersection(segment.reply_ids):
                raise ValueError("Off-topic segments cannot overlap")
            seen.update(segment.reply_ids)
        if seen.intersection(self.decision.evidence_ids):
            raise ValueError("Off-topic replies cannot support the application outcome")
        if isinstance(self.decision, ContractTermination):
            required_role = (
                "manager"
                if self.decision.termination_state == "completed_reported"
                else "visitor"
            )
            if not any(
                index[ref].role == required_role for ref in self.decision.evidence_ids
            ):
                raise ValueError(
                    "Termination must cite the speaker supporting its state"
                )
        if isinstance(self.decision, Submitted):
            manager_replies = [
                index[ref]
                for ref in self.decision.evidence_ids
                if index[ref].role == "manager"
            ]
            if not manager_replies:
                raise ValueError("Submitted requires evidence from a manager reply")
            reference = self.decision.application_reference
            if reference is not None and not any(
                reference in reply.text for reply in manager_replies
            ):
                raise ValueError(
                    "Application reference must be copied from a cited manager reply"
                )
        if (
            isinstance(self.decision, NotSubmitted)
            and self.decision.outcome
            in {
                "technical_check",
                "unavailable_reported",
            }
            and not any(
                index[ref].role == "manager" for ref in self.decision.evidence_ids
            )
        ):
            raise ValueError(
                "A technical outcome requires evidence from a manager reply"
            )
        return self


CriterionId = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")]


class Criterion(Contract):
    id: CriterionId
    title: Text
    rubric: Text


class ChecklistConfig(Contract):
    version: Text
    criteria: Annotated[list[Criterion], Field(min_length=1)]

    @model_validator(mode="after")
    def unique_criteria(self) -> Self:
        if len({item.id for item in self.criteria}) != len(self.criteria):
            raise ValueError("Checklist configuration has duplicate criterion IDs")
        return self


class ChecklistRegistry(Contract):
    active_version: Text
    versions: dict[Text, list[Criterion]]

    @model_validator(mode="after")
    def check_versions(self) -> Self:
        if self.active_version not in self.versions:
            raise ValueError("The active checklist version must exist in the registry")
        for version, criteria in self.versions.items():
            ChecklistConfig(version=version, criteria=criteria)
        return self


class ChecklistItem(Contract):
    id: CriterionId
    status: Literal["met", "partial", "missed", "not_applicable", "unverifiable"]
    finding: Text
    evidence_ids: list[ReplyId]

    @model_validator(mode="after")
    def positive_finding_evidence(self) -> Self:
        if self.status in {"met", "partial"} and not self.evidence_ids:
            raise ValueError("Met and partial require supporting replies")
        return self


def validate_checklist(items, completed_count, info):
    index = reply_index(info)
    config = (info.context or {}).get("checklist_config")
    if not isinstance(config, ChecklistConfig):
        raise ValueError("Pass the checklist snapshot as validation context")
    expected = {item.id for item in config.criteria}
    actual = {item.id for item in items}
    if expected != actual or len(actual) != len(items):
        raise ValueError(
            f"Checklist IDs must appear exactly once; missing={sorted(expected - actual)}, extra={sorted(actual - expected)}"
        )
    for item in items:
        validate_refs(item.evidence_ids, index)
    if completed_count is None:
        if (info.context or {}).get("require_count"):
            raise ValueError("Supply checklist_completed_count from the model")
    elif completed_count != sum(item.status == "met" for item in items):
        raise ValueError(
            "checklist_completed_count must equal the number of met criteria"
        )


class ChecklistReview(Contract):
    checklist: list[ChecklistItem]
    checklist_completed_count: Annotated[int, Field(ge=0)]

    @model_validator(mode="after")
    def check_result(self, info: ValidationInfo) -> Self:
        validate_checklist(self.checklist, self.checklist_completed_count, info)
        return self


class ClientFeedback(Contract):
    question_ids: Evidence
    answer_ids: list[ReplyId]
    answer_quote: Text | None


class ClientProblem(Contract):
    topic: Text
    description: Text
    visitor_ids: Evidence


class Observation(Contract):
    text: Text
    evidence_ids: Evidence


class Need(Observation):
    topic: Literal[
        "purpose",
        "seasonality",
        "budget",
        "current_connection",
        "equipment",
        "wifi",
        "other",
    ]


class Question(Contract):
    topic: Text
    question_ids: Evidence
    answer_ids: list[ReplyId]
    status: Literal["answered", "partial", "promised", "unanswered", "unclear"]


class Payment(Observation):
    component: Literal[
        "first_payment",
        "prepayment",
        "recurring",
        "connection",
        "installation",
        "terminal",
        "router",
        "extra_work",
        "total",
        "other",
    ]


class Offer(Contract):
    tariff_as_spoken: Text | None
    speed_as_spoken: Text | None
    period_as_spoken: Text | None
    is_alternative: bool
    amounts: list[Payment]
    evidence_ids: Evidence


class Barrier(Contract):
    topic: Literal[
        "first_payment",
        "recurring_price",
        "monthly_alternative",
        "competitor",
        "seasonality",
        "own_router",
        "terminal",
        "coverage",
        "installation",
        "terms",
        "other",
    ]
    description: Text
    visitor_ids: Evidence
    reason_question_ids: list[ReplyId]
    handling_status: Literal["ignored", "attempted", "addressed", "unverifiable"]
    manager_response_ids: list[ReplyId]
    reaction: Literal["resolved", "still_open", "rejected", "unexpressed"]
    reaction_ids: list[ReplyId]


class DecisionReason(Contract):
    relation: Literal["deferral", "final_refusal", "termination", "not_explicit"]
    claim: Text | None
    visitor_ids: list[ReplyId]
    decision_quote: Text | None

    @model_validator(mode="after")
    def check_support(self) -> Self:
        if self.relation == "not_explicit":
            if (
                self.claim is not None
                or self.visitor_ids
                or self.decision_quote is not None
            ):
                raise ValueError(
                    "For not_explicit, claim and decision_quote must be null and visitor_ids must be empty"
                )
        elif (
            self.claim is None
            or len(self.visitor_ids) != 1
            or self.decision_quote is None
        ):
            raise ValueError(
                "An explicit reason requires a claim and one exact visitor quote that links decision and reason"
            )
        return self


class ProviderPosition(Contract):
    status: Literal[
        "available_reported",
        "unavailable_reported",
        "restriction_reported",
        "check_needed",
        "unknown",
    ]
    reason_as_spoken: Text | None
    duration_as_spoken: Text | None
    alternative_as_spoken: Text | None
    evidence_ids: Evidence


class ScopedProviderPosition(ProviderPosition):
    scope: Literal["visit_address", "other_address", "commercial_terms", "other"]


class Commitment(Contract):
    action: Text
    responsible_as_spoken: Text | None
    deadline_as_spoken: Text | None
    channel_as_spoken: Text | None
    evidence_ids: Evidence


class NoApplicationReview(Contract):
    conversation_quality: Literal["usable", "partial", "unclear"]
    decision_reason: DecisionReason
    routing_conflict: Observation | None
    needs: list[Need]
    questions: list[Question]
    offers: list[Offer]
    barriers: list[Barrier]
    provider_positions: list[ProviderPosition]
    checklist: list[ChecklistItem]
    commitments: list[Commitment]
    recommendation: Observation | None
    checklist_completed_count: Annotated[int, Field(ge=0)] | None = None
    client_feedback: ClientFeedback | None = None
    client_problems: list[ClientProblem] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_result(self, info: ValidationInfo) -> Self:
        index = reply_index(info)
        order = {reply_id: position for position, reply_id in enumerate(index)}
        routing = (info.context or {}).get("routing")
        if not isinstance(routing, RoutingDecision) or not isinstance(
            routing.decision, (NotSubmitted, ContractTermination)
        ):
            raise ValueError(
                "Pass a validated not_submitted or termination routing decision as context"
            )
        validate_checklist(self.checklist, self.checklist_completed_count, info)
        if (info.context or {}).get("require_count") and not {
            "client_feedback",
            "client_problems",
        } <= self.model_fields_set:
            raise ValueError(
                "Supply client_feedback and client_problems explicitly, using null or [] when absent"
            )
        for problem in self.client_problems:
            validate_refs(problem.visitor_ids, index)
            if any(index[ref].role != "visitor" for ref in problem.visitor_ids):
                raise ValueError("Client problems require visitor evidence")
        feedback = self.client_feedback
        if feedback is not None:
            validate_refs(feedback.question_ids + feedback.answer_ids, index)
            if any(
                index[ref].role != "manager" for ref in feedback.question_ids
            ) or any(index[ref].role != "visitor" for ref in feedback.answer_ids):
                raise ValueError(
                    "Feedback requires a manager question and visitor answer"
                )
            if bool(feedback.answer_ids) != (feedback.answer_quote is not None):
                raise ValueError(
                    "Feedback quote is required exactly when an answer exists"
                )
            if feedback.answer_quote is not None and not any(
                feedback.answer_quote in index[ref].text for ref in feedback.answer_ids
            ):
                raise ValueError(
                    "Feedback quote must be copied verbatim from the answer"
                )
            if any(
                order[ref] <= max(order[q] for q in feedback.question_ids)
                for ref in feedback.answer_ids
            ):
                raise ValueError("Feedback answer must follow the feedback question")
        for entry in [
            *self.needs,
            *self.offers,
            *self.provider_positions,
            *self.checklist,
            *self.commitments,
        ]:
            validate_refs(entry.evidence_ids, index)
        if self.routing_conflict is not None:
            validate_refs(self.routing_conflict.evidence_ids, index)
            if self.decision_reason.relation != "not_explicit":
                raise ValueError(
                    "Do not assign an explicit reason while the outcome is disputed"
                )
        if self.decision_reason.relation != "not_explicit":
            reason = self.decision_reason
            validate_refs(reason.visitor_ids, index)
            if any(index[ref].role != "visitor" for ref in reason.visitor_ids):
                raise ValueError(
                    "An explicit decision reason requires visitor evidence"
                )
            if reason.decision_quote not in index[reason.visitor_ids[0]].text:
                raise ValueError(
                    "decision_quote must be copied verbatim from the identified visitor reply"
                )
            compatible = {
                "deferral": {"considering", "agreed_not_submitted", "technical_check"},
                "final_refusal": {"declined"},
                "termination": {"contract_termination"},
            }
            outcome = (
                routing.decision.outcome
                if isinstance(routing.decision, NotSubmitted)
                else "contract_termination"
            )
            if outcome not in compatible[reason.relation]:
                raise ValueError(
                    "Decision reason conflicts with the locked routing outcome"
                )
        for offer in self.offers:
            for amount in offer.amounts:
                validate_refs(amount.evidence_ids, index)
        price = next(
            (item for item in self.checklist if item.id == "full_price_and_terms"), None
        )
        if (
            price is not None
            and price.status == "missed"
            and any(
                amount.component in {"first_payment", "total"}
                and any(index[ref].role == "manager" for ref in amount.evidence_ids)
                for offer in self.offers
                for amount in offer.amounts
            )
        ):
            raise ValueError(
                "full_price_and_terms cannot be missed when a first payment or total was quoted; an unitemized total is partial"
            )
        for question in self.questions:
            validate_refs(question.question_ids + question.answer_ids, index)
            if not (info.context or {}).get("legacy") and (
                any(index[ref].role != "visitor" for ref in question.question_ids)
                or any(index[ref].role != "manager" for ref in question.answer_ids)
            ):
                raise ValueError(
                    "Question references must be visitor questions and manager answers"
                )
            if (
                not (info.context or {}).get("legacy")
                and question.status == "unanswered"
                and question.answer_ids
            ):
                raise ValueError("Unanswered questions cannot have answer references")
            if (
                question.status in {"answered", "partial", "promised"}
                and not question.answer_ids
            ):
                raise ValueError(
                    "Question status requires an answer or a promise reference"
                )
        for position in self.provider_positions:
            if position.status != "unknown" and not any(
                index[ref].role == "manager" for ref in position.evidence_ids
            ):
                raise ValueError("Provider position requires evidence from the manager")
        for barrier in self.barriers:
            validate_refs(
                barrier.visitor_ids
                + barrier.reason_question_ids
                + barrier.manager_response_ids
                + barrier.reaction_ids,
                index,
            )
            if (
                barrier.handling_status in {"attempted", "addressed"}
                and not barrier.manager_response_ids
            ):
                raise ValueError(
                    "A handling attempt requires evidence of the manager's response"
                )
            if any(
                index[ref].role != "manager"
                for ref in barrier.manager_response_ids + barrier.reason_question_ids
            ):
                raise ValueError("An answer or clarification must use manager evidence")
            if any(
                index[ref].role != "visitor"
                for ref in barrier.visitor_ids + barrier.reaction_ids
            ):
                raise ValueError("An objection or reaction must use visitor evidence")
            if (barrier.reaction == "unexpressed") == bool(barrier.reaction_ids):
                raise ValueError(
                    "Supply reaction evidence exactly when a reaction is expressed"
                )
            if barrier.reaction == "resolved" and not barrier.manager_response_ids:
                raise ValueError(
                    "Resolution requires a manager answer before the visitor reaction"
                )
            if barrier.manager_response_ids and barrier.reaction_ids:
                positions = [order[ref] for ref in barrier.manager_response_ids]
                anchor = (
                    max(positions) if barrier.reaction == "resolved" else min(positions)
                )
                early = [ref for ref in barrier.reaction_ids if order[ref] <= anchor]
                if early:
                    raise ValueError(
                        f"{barrier.topic}: reaction IDs {', '.join(early)} must be after the cited answer; use unexpressed if there is no later reaction"
                    )
        if self.recommendation is not None:
            validate_refs(self.recommendation.evidence_ids, index)
        return self


class ExtractedReview(NoApplicationReview):
    """Model response before projecting availability into the public v4 review."""

    provider_positions: list[ScopedProviderPosition]


def collect_evidence_ids(node: dict | list) -> set[str]:
    """Collect evidence links from the serialized review contract."""
    if isinstance(node, list):
        return {
            ref
            for item in node
            if isinstance(item, dict)
            for ref in collect_evidence_ids(item)
        }
    evidence = set()
    for key, value in node.items():
        if key.endswith("_ids") and isinstance(value, list):
            evidence.update(value)
        elif isinstance(value, (dict, list)):
            evidence.update(collect_evidence_ids(value))
    return evidence


class VisitResultEnvelope(Contract):
    """Transferable v4 result with enough source context for downstream validation."""

    schema_version: Literal["skynet.visit-result.v4", "skynet.visit-result.v5"]
    visit_id: Text
    shift_id: Text
    transcript_id: Text
    model_id: Text
    prompt_version: Text
    checklist_config: ChecklistConfig
    transcript: Transcript
    routing: RoutingDecision | None
    review: NoApplicationReview | None
    checklist_review: ChecklistReview | None = None
    status: Literal["reviewed", "awaiting_crm_verification", "needs_review"]
    coverage_verification: Literal["not_verified"]
    tariff_verification: Literal["not_verified"]

    @model_validator(mode="after")
    def check_flow(self) -> Self:
        decision = self.routing.decision if self.routing is not None else None
        if self.review is not None and not isinstance(
            decision, (NotSubmitted, ContractTermination)
        ):
            raise ValueError("Only a visit without an application can carry a review")
        if self.checklist_review is not None and not isinstance(decision, Submitted):
            raise ValueError("Checklist-only analysis is reserved for submitted visits")
        expected = "needs_review"
        if (
            isinstance(decision, Submitted)
            and self.schema_version == "skynet.visit-result.v4"
        ):
            expected = "awaiting_crm_verification"
        elif (
            isinstance(decision, Submitted)
            and self.checklist_review is not None
            or self.review is not None
            and self.review.routing_conflict is None
        ):
            expected = "reviewed"
        if (
            self.schema_version == "skynet.visit-result.v5"
            and self.review is not None
            and self.review.checklist_completed_count is None
        ):
            raise ValueError("v5 review requires checklist_completed_count")
        if self.status != expected:
            raise ValueError(f"Status conflicts with visit result; expected {expected}")
        return self

    @classmethod
    def from_payload(cls, data: dict) -> Self:
        transcript = Transcript.model_validate(data.get("transcript"))
        config = ChecklistConfig.model_validate(data.get("checklist_config"))
        context = {
            "transcript": transcript,
            "checklist_config": config,
            "legacy": data.get("schema_version") == "skynet.visit-result.v4",
            "require_count": data.get("schema_version") == "skynet.visit-result.v5",
        }
        raw_routing = data.get("routing")
        if raw_routing is not None:
            context["routing"] = RoutingDecision.model_validate(
                raw_routing, context=context
            )
        return cls.model_validate(data, context=context)
