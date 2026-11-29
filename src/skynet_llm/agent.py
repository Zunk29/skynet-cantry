"""Route one consultation, review eligible visits and validate the service payload."""

import re
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ValidationError

from .contracts import (
    ChecklistConfig,
    ChecklistRegistry,
    ChecklistReview,
    ContractTermination,
    ExtractedReview,
    NotSubmitted,
    RoutingDecision,
    Submitted,
    Transcript,
    VisitResultEnvelope,
    collect_evidence_ids,
    parse_txt,
)
from .presentation import TxtAnalysis, project_checklist, visit_facts
from .prompts import PROMPT_VERSION, RESOURCES, load_prompt, with_schema
from .transport import (
    ModelTransport,
    ModelTransportError,
    NonRetryableModelTransportError,
    configured_transport,
)
from .verification import verify_dispute, verify_offer_origin

DEFAULT_CONFIG = RESOURCES / "checklists" / "registry.json"
Coverage = Literal["complete", "excerpt", "unknown"]
COVERAGE = ("complete", "excerpt", "unknown")
ROLE_PREFIX = {
    "менеджер": "МЕНЕДЖЕР",
    "клиент": "ПОСЕТИТЕЛЬ",
    "посетитель": "ПОСЕТИТЕЛЬ",
    "неизвестно": "НЕИЗВЕСТНО",
}


def parse_consultation(text: str) -> Transcript:
    source = text.removeprefix("\ufeff")
    lines = [
        (number, line.strip())
        for number, line in enumerate(source.splitlines(), 1)
        if line.strip()
    ]
    if not lines:
        raise ValueError("Файл TXT пуст")
    if re.match(r"^R\d+\s*\|", lines[0][1]):
        return parse_txt(source)
    normalized = []
    for index, (line_number, line) in enumerate(lines, 1):
        label, separator, speech = line.partition(":")
        role = ROLE_PREFIX.get(label.strip().casefold())
        if not separator or role is None or not speech.strip():
            raise ValueError(
                f"Строка {line_number}: ожидается 'Менеджер: реплика' или 'Клиент: реплика'"
            )
        normalized.append(f"R{index:03d} | {role} | {speech.strip()}")
    return parse_txt("\n".join(normalized))


def load_checklist(
    path: str | Path = DEFAULT_CONFIG, version: str | None = None
) -> ChecklistConfig:
    registry = ChecklistRegistry.model_validate_json(
        Path(path).read_text(encoding="utf-8-sig")
    )
    selected = registry.active_version if version is None else version
    if selected not in registry.versions:
        raise ValueError(f"Не найдена версия чек-листа: {selected}")
    return ChecklistConfig(version=selected, criteria=registry.versions[selected])


def _stage(transport, model: type[BaseModel], instructions, data, context):
    rules = with_schema(instructions, model)
    attempts = []
    previous = None
    for _ in range(2):
        candidate = dict(data)
        if attempts:
            candidate["repair"] = {
                "errors": attempts[-1]["error"][:1000],
                "previous_answer": previous,
            }
        telemetry = {}
        stop = False
        try:
            message = transport.complete(rules, candidate)
            telemetry = message.telemetry
            previous = message.text
            parsed = model.model_validate_json(previous, context=context)
        except ValidationError as exc:
            error = "; ".join(
                f"{item['loc']}: {item['msg']}"
                for item in exc.errors(include_input=False)
            )
        except ModelTransportError as exc:
            error = str(exc)
            stop = isinstance(exc, NonRetryableModelTransportError)
        else:
            return parsed, {
                "status": "ok",
                **telemetry,
                "attempts": [*attempts, {"status": "ok", **telemetry}],
                "earlier_errors": [item["error"] for item in attempts],
            }
        attempts.append({"status": "failed", **telemetry, "error": error[:1500]})
        if stop:
            break
    return None, {
        "status": "needs_review",
        "attempts": attempts,
        "errors": [item["error"] for item in attempts],
    }


def analyze_txt(
    path: str | Path,
    *,
    source_coverage: Coverage = "unknown",
    visit_id: str | None = None,
    shift_id: str | None = None,
    config_path: str | Path = DEFAULT_CONFIG,
    checklist_version: str | None = None,
    transport: ModelTransport | None = None,
    category: Literal["green", "gray", "red"] | None = None,
) -> dict[str, Any]:
    """Return one JSON-compatible result. Malformed TXT is rejected before inference."""
    path = Path(path)
    if path.suffix.lower() != ".txt":
        raise ValueError("На входе ожидается файл .txt в кодировке UTF-8")
    if source_coverage not in COVERAGE:
        raise ValueError("Полнота записи должна быть complete, excerpt или unknown")
    if category is not None and category not in {"green", "gray", "red"}:
        raise ValueError("Категория должна быть green, gray или red")
    original = path.read_bytes()
    transcript = parse_consultation(original.decode("utf-8-sig"))
    config = load_checklist(config_path, checklist_version)
    transport = configured_transport() if transport is None else transport
    data = {
        "transcript": transcript.model_dump(mode="json"),
        "source_coverage": source_coverage,
    }
    if category is not None:
        data["source_category"] = category
    context = {
        "transcript": transcript,
        "checklist_config": config,
        "require_count": True,
        "source_category": category,
    }
    route_parts = (
        ("route", "route_rules")
        if source_coverage == "complete"
        else ("route", "route_rules", "route_open_fragment")
    )
    route, route_audit = _stage(
        transport, RoutingDecision, load_prompt(*route_parts), data, context
    )
    audit = {"route": route_audit}
    review = None
    review_payload = None
    checklist_review = None
    decision = route.decision if route else None
    if isinstance(decision, Submitted):
        checklist_review, audit["checklist"] = _stage(
            transport,
            ChecklistReview,
            load_prompt("checklist"),
            {**data, "checklist_config": config.model_dump(mode="json")},
            context,
        )
    elif isinstance(decision, (NotSubmitted, ContractTermination)):
        instructions = (
            load_prompt("review", "review_rules")
            + f"\n\nЗафиксированный исход: {getattr(decision, 'outcome', decision.status)}."
        )
        review, audit["review"] = _stage(
            transport,
            ExtractedReview,
            instructions,
            {
                **data,
                "validated_outcome": route.model_dump(mode="json"),
                "checklist_config": config.model_dump(mode="json"),
            },
            {**context, "routing": route},
        )
    if review is not None:
        review_payload = review.model_dump(mode="json", exclude={"provider_positions"})
        review_payload["provider_positions"] = [
            position.model_dump(mode="json", exclude={"scope"})
            for position in review.provider_positions
            if position.scope == "visit_address"
        ]
        excluded_positions = [
            position.model_dump(mode="json")
            for position in review.provider_positions
            if position.scope != "visit_address"
        ]
        if excluded_positions:
            audit["provider_positions_excluded"] = excluded_positions
    status = "needs_review"
    if (
        isinstance(decision, Submitted)
        and checklist_review is not None
        or review is not None
        and review.routing_conflict is None
    ):
        status = "reviewed"
    card = VisitResultEnvelope.from_payload(
        {
            "schema_version": "skynet.visit-result.v5",
            "visit_id": visit_id or path.stem,
            "shift_id": shift_id or "local",
            "transcript_id": sha256(original).hexdigest(),
            "model_id": transport.model_id,
            "prompt_version": PROMPT_VERSION,
            "checklist_config": config.model_dump(mode="json"),
            "transcript": data["transcript"],
            "routing": route.model_dump(mode="json") if route else None,
            "review": review_payload,
            "checklist_review": checklist_review.model_dump(mode="json")
            if checklist_review
            else None,
            "status": status,
            "coverage_verification": "not_verified",
            "tariff_verification": "not_verified",
        }
    ).model_dump(mode="json")
    card = verify_dispute(card, audit, transport)
    card = verify_offer_origin(card, audit, transport)
    if card["review"] is not None:
        tagged = {
            ref for segment in route.off_topic_segments for ref in segment.reply_ids
        }
        disputed = tagged.intersection(collect_evidence_ids(card["review"]))
        if disputed:
            audit["off_topic_ids_requiring_review"] = sorted(disputed)
    display, flags = project_checklist(card, source_coverage)
    return TxtAnalysis.from_payload(
        {
            "schema_version": "skynet.txt-analysis.v2",
            "category": category,
            "checklist_completed_count": (
                card["checklist_review"] or card["review"] or {}
            ).get("checklist_completed_count"),
            "source_coverage": source_coverage,
            "visit_facts": visit_facts(card),
            "result": card,
            "checklist_for_display": display,
            "coaching_flags": flags,
            "audit": audit,
        }
    ).model_dump(mode="json")
