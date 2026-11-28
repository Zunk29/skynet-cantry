"""Selective semantic checks. Uncertain results never change the visit route."""

from typing import Literal

from pydantic import Field, ValidationError

from .contracts import Contract, Evidence, ReplyId, Text, VisitResultEnvelope
from .guardrails import validation_summary
from .prompts import load_prompt, with_schema
from .transport import ModelSecurityError, ModelTransportError

DISPUTE_RULES = {
    "technical_check": ("availability", "manager"),
    "unavailable_reported": ("availability", "manager"),
    "agreed_not_submitted": ("application", "manager"),
    "considering": ("visitor_intent", "visitor"),
}


class DisputeVerdict(Contract):
    relation: Literal["compatible", "contradicts", "unclear"]
    dimension: Literal["application", "availability", "visitor_intent", "recording"]
    evidence_ids: Evidence
    explanation: Text


class OfferVerdict(Contract):
    index: int = Field(ge=0)
    status: Literal["offered", "not_offered", "unverifiable"]
    manager_evidence_id: ReplyId | None
    quote: Text | None


class OfferVerdicts(Contract):
    verdicts: list[OfferVerdict]


def _judge(transport, model, prompt_name, data):
    message = transport.complete(with_schema(load_prompt(prompt_name), model), data)
    return model.model_validate_json(message.text), message.telemetry


def _updated(card, review, **fields):
    return VisitResultEnvelope.from_payload(
        {**card, "review": review, **fields}
    ).model_dump(mode="json")


def verify_dispute(card, audit, transport):
    review = card["review"]
    dispute = review["routing_conflict"] if review else None
    if dispute is None:
        return card
    decision = card["routing"]["decision"]
    rule = DISPUTE_RULES.get(decision.get("outcome"))
    if rule is None:
        return card
    dimension, role = rule
    replies = card["transcript"]["replies"]
    source = {item["id"]: item for item in replies}
    try:
        verdict, telemetry = _judge(
            transport,
            DisputeVerdict,
            "dispute",
            {"decision": decision, "dispute": dispute, "replies": replies},
        )
        refs = set(verdict.evidence_ids)
        route_refs = refs.intersection(decision["evidence_ids"])
        if (
            not refs <= source.keys()
            or not route_refs
            or not refs.intersection(dispute["evidence_ids"])
        ):
            raise ValueError(
                "Dispute verdict must cite the route and disputed evidence from this visit"
            )
        role_refs = route_refs if role == "visitor" else refs
        clear = (
            verdict.relation == "compatible"
            and verdict.dimension == dimension
            and any(source[ref]["role"] == role for ref in role_refs)
        )
        audit["routing_dispute"] = {
            "status": "keep_route_clear_conflict"
            if clear
            else "keep_route_manual_review",
            "previous_conflict": dispute,
            "verdict": verdict.model_dump(mode="json"),
            **telemetry,
        }
        if clear:
            return _updated(
                card, {**review, "routing_conflict": None}, status="reviewed"
            )
    except (ValueError, ModelTransportError) as exc:
        audit["routing_dispute"] = {
            "status": "needs_review",
            "error": validation_summary(exc)
            if isinstance(exc, ValidationError)
            else str(exc),
            "previous_conflict": dispute,
        }
        if isinstance(exc, ModelSecurityError):
            audit["routing_dispute"]["security_blocked"] = True
            return _updated(card, None, status="needs_review")
    return card


def verify_offer_origin(card, audit, transport):
    review = card["review"]
    if review is None or not review["offers"]:
        return card
    replies = card["transcript"]["replies"]
    source = {item["id"]: item for item in replies}
    candidates = {
        idx: offer
        for idx, offer in enumerate(review["offers"])
        if not offer["amounts"]
        or any(source[ref]["role"] != "manager" for ref in offer["evidence_ids"])
    }
    if not candidates:
        return card
    confirmed_refs = {}
    try:
        checked, telemetry = _judge(
            transport,
            OfferVerdicts,
            "offer_origin",
            {
                "candidates": [
                    {"index": idx, **offer} for idx, offer in candidates.items()
                ],
                "replies": replies,
            },
        )
        verdicts = {item.index: item for item in checked.verdicts}
        if len(checked.verdicts) != len(candidates) or set(verdicts) != set(candidates):
            raise ValueError("Each offer candidate needs exactly one verdict")
        for item in verdicts.values():
            if item.status == "offered":
                reply = source.get(item.manager_evidence_id)
                if (
                    reply is None
                    or reply["role"] != "manager"
                    or not item.quote
                    or item.quote not in reply["text"]
                ):
                    raise ValueError(
                        "Offer evidence must be copied verbatim from a manager reply"
                    )
                confirmed_refs[item.index] = item.manager_evidence_id
            elif item.manager_evidence_id is not None or item.quote is not None:
                raise ValueError(
                    "Unconfirmed offer must carry null quote and manager ID"
                )
        excluded = {idx for idx, item in verdicts.items() if item.status != "offered"}
        audit["offer_origin"] = {
            "status": "verified",
            "verdicts": [item.model_dump(mode="json") for item in verdicts.values()],
            "excluded": [candidates[idx] for idx in sorted(excluded)],
            **telemetry,
        }
    except ModelSecurityError as exc:
        audit["offer_origin"] = {
            "status": "needs_review",
            "security_blocked": True,
            "error": str(exc),
        }
        return _updated(card, None, status="needs_review")
    except (ValueError, ModelTransportError) as exc:
        excluded = set(candidates)
        confirmed_refs.clear()
        audit["offer_origin"] = {
            "status": "unverified",
            "error": validation_summary(exc)
            if isinstance(exc, ValidationError)
            else str(exc),
            "excluded": list(candidates.values()),
        }
    offers = []
    for idx, offer in enumerate(review["offers"]):
        if idx in excluded:
            continue
        verified_ref = confirmed_refs.get(idx)
        if verified_ref and verified_ref not in offer["evidence_ids"]:
            offer = {**offer, "evidence_ids": [verified_ref, *offer["evidence_ids"]]}
        offers.append(offer)
    return _updated(card, {**review, "offers": offers})
