"""Validated analysis boundary and explicitly opt-in core/teaching adapters."""

from __future__ import annotations

import re
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Literal, Protocol, cast

from skynet_llm.agent import DEFAULT_CONFIG, analyze_txt, load_checklist
from skynet_llm.contracts import (
    ChecklistConfig,
    ClientFeedback,
    ContractTermination,
    NotSubmitted,
    Submitted,
)
from skynet_llm.presentation import TxtAnalysis, project_checklist, visit_facts
from skynet_llm.prompts import PROMPT_VERSION
from skynet_llm.transport import ModelTransport
from skynet_llm.viewer import load_examples

from .dto import (
    Category,
    Checklist,
    ChecklistItem,
    ChecklistStatus,
    Evidence,
    EvidenceBasis,
    Finding,
    FindingKind,
    Outcome,
    ReplyRole,
    SourceCoverage,
    StoredAnalysisStatus,
    VerificationState,
)
from .import_sources import (
    ImportSourceError,
    ParsedSegment,
    canonical_transcript,
    transcript_to_txt,
    validate_classification,
)

DEMO_MODEL = "signal-teaching-analysis-v1"
UNMATCHED_MODEL = "signal-demo-unmatched-v1"
DEMO_PROMPT = "signal-teaching-replay-v1"


@dataclass(frozen=True)
class AnalysisMetadata:
    model_id: str
    prompt_version: str
    rubric_version: str
    source_coverage: SourceCoverage
    demo: bool


@dataclass(frozen=True)
class ValidatedAnalysisProjection:
    full_report: TxtAnalysis
    metadata: AnalysisMetadata
    guideline_snapshot: ChecklistConfig
    checklist_completed_count: int | None
    status: StoredAnalysisStatus
    checklist: Checklist
    findings: list[Finding]
    category: Category | None
    outcome: Outcome
    client_feedback: ClientFeedback | None = None

    @property
    def report(self) -> dict[str, Any]:
        return self.full_report.model_dump(mode="json")


class AnalysisAdapter(Protocol):
    def analyze(
        self,
        segment: ParsedSegment,
        *,
        visit_id: str,
        shift_id: str,
        checklist_version: str | None = None,
    ) -> ValidatedAnalysisProjection: ...


def _classification(
    segment: ParsedSegment, report: TxtAnalysis
) -> tuple[Category | None, Outcome]:
    validate_classification(segment.category, segment.outcome)
    if segment.category is not None or segment.outcome != Outcome.UNDETERMINED:
        return segment.category, segment.outcome
    if report.result.status == "needs_review" or report.result.routing is None:
        return None, Outcome.UNDETERMINED
    decision = report.result.routing.decision
    if isinstance(decision, Submitted):
        return Category.GREEN, Outcome.APPLICATION_CREATED
    if isinstance(decision, ContractTermination):
        return Category.RED, Outcome.CONTRACT_TERMINATION
    if isinstance(decision, NotSubmitted):
        if decision.outcome == "declined":
            return Category.RED, Outcome.APPLICATION_DECLINED
        return Category.GRAY, Outcome.OTHER
    return None, Outcome.UNDETERMINED


def _findings(report: TxtAnalysis) -> list[Finding]:
    card = report.result
    if card.status != "reviewed" or card.review is None:
        return []
    index = {reply.id: reply for reply in card.transcript.replies}
    criteria = {criterion.id: criterion for criterion in card.checklist_config.criteria}

    def evidence(ids: list[str]) -> list[Evidence]:
        return [
            Evidence(
                reply_id=ref,
                role=ReplyRole(index[ref].role),
                text=index[ref].text,
            )
            for ref in dict.fromkeys(ids)
        ]

    findings = []
    for item in report.checklist_for_display:
        if item.status not in {"missed", "partial"}:
            continue
        if not item.evidence_ids:
            # Today's core deliberately suppresses such missed items. Do not
            # manufacture absence findings, even though the DTO allows them.
            continue
        findings.append(
            Finding(
                kind=FindingKind.MANAGER_ERROR,
                title=criteria[item.id].title,
                description=item.finding,
                guideline_item=item.id,
                recommendation=None,
                evidence_basis=EvidenceBasis.EXPLICIT_STATEMENT,
                verification_state=VerificationState.UNVERIFIED,
                evidence=evidence(item.evidence_ids),
            )
        )
    if card.schema_version == "skynet.visit-result.v5":
        feedback_ids = (
            set(card.review.client_feedback.answer_ids)
            if card.review.client_feedback
            else set()
        )
        findings.extend(
            Finding(
                kind=FindingKind.CLIENT_PROBLEM,
                title=problem.topic,
                description=problem.description,
                guideline_item=None,
                recommendation=None,
                evidence_basis=(
                    EvidenceBasis.EXPLICIT_FEEDBACK
                    if feedback_ids.intersection(problem.visitor_ids)
                    else EvidenceBasis.EXPLICIT_STATEMENT
                ),
                verification_state=VerificationState.REPORTED,
                evidence=evidence(problem.visitor_ids),
            )
            for problem in card.review.client_problems
        )
        return findings
    problem = re.compile(
        r"\b(?:не работает|не ловит|пропада[ею]|обрыв|нет (?:интернета|связи)|"
        r"не подход|не устраива|не могу|не оформля|"
        r"нет[^.!?]*ответ|не дали|невыяснен|неизвестн)|"
        r"(?<!не )\b(?:плох(?:ой|ая|о)|слаб(?:ый|ая)|тормозит|дорог|трудно|волну)",
        re.IGNORECASE,
    )

    def direct_problem(text: str) -> bool:
        # A question/hypothetical or negated concern is not a reported incident.
        return any(
            problem.search(sentence) is not None
            and not sentence.rstrip().endswith("?")
            and re.search(r"\b(?:если|вдруг)\b", sentence, re.IGNORECASE) is None
            for sentence in re.split(r"(?<=[.!?])\s+", text)
        )

    for barrier in card.review.barriers:
        direct = any(direct_problem(index[ref].text) for ref in barrier.visitor_ids)
        if not direct and not problem.search(barrier.description):
            # A neutral question/comparison/need is not itself a client problem.
            continue
        findings.append(
            Finding(
                kind=FindingKind.CLIENT_PROBLEM,
                title=barrier.topic,
                description=barrier.description,
                guideline_item=None,
                recommendation=None,
                evidence_basis=EvidenceBasis.EXPLICIT_STATEMENT,
                verification_state=(
                    VerificationState.REPORTED
                    if direct
                    else VerificationState.UNVERIFIED
                ),
                evidence=evidence(barrier.visitor_ids),
            )
        )
    # Neutral purpose/budget/equipment needs are not themselves problems.
    barrier_refs = {
        ref for barrier in card.review.barriers for ref in barrier.visitor_ids
    }
    for need in card.review.needs:
        visitors = [
            ref
            for ref in need.evidence_ids
            if index[ref].role == "visitor" and direct_problem(index[ref].text)
        ]
        if (
            need.topic not in {"current_connection", "wifi", "equipment"}
            or not visitors
            or not problem.search(need.text)
            or set(visitors).issubset(barrier_refs)
        ):
            continue
        findings.append(
            Finding(
                kind=FindingKind.CLIENT_PROBLEM,
                title=need.topic,
                description=need.text,
                guideline_item=None,
                recommendation=None,
                evidence_basis=EvidenceBasis.EXPLICIT_STATEMENT,
                verification_state=VerificationState.REPORTED,
                evidence=evidence(visitors),
            )
        )
    return findings


def validate_analysis_projection(
    payload: object,
    segment: ParsedSegment,
    *,
    visit_id: str,
    shift_id: str,
    expected_snapshot: ChecklistConfig | None = None,
    expected_model_id: str | None = None,
    expected_prompt_version: str | None = None,
    demo: bool = False,
) -> ValidatedAnalysisProjection:
    """Reject foreign/corrupt analysis before it becomes an accepted stored row."""
    # Core from_payload assumes these containers/keys before Pydantic validation.
    # Validate the parsed JSON shape here, not by masking arbitrary core failures.
    if not isinstance(payload, dict) or not isinstance(payload.get("result"), dict):
        raise ValueError("Analysis report and result must be objects")
    if payload.get("source_coverage") not in ("complete", "excerpt", "unknown"):
        raise ValueError("Analysis report requires valid source_coverage")
    report = TxtAnalysis.from_payload(payload)
    card = report.result
    if card.visit_id != visit_id or card.shift_id != shift_id:
        raise ValueError("Analysis belongs to another visit/session")
    if canonical_transcript(card.transcript) != canonical_transcript(
        segment.normalized_transcript
    ):
        raise ValueError("Analysis transcript differs from the current segment")
    if report.source_coverage != segment.source_coverage.value:
        raise ValueError("Analysis coverage differs from the current source")
    if expected_snapshot is not None and card.checklist_config != expected_snapshot:
        raise ValueError("Analysis checklist differs from the requested snapshot")
    for value in (card.model_id, card.prompt_version, card.checklist_config.version):
        if not value.strip():
            raise ValueError("Analysis version metadata must be nonempty")
    if expected_model_id is not None and card.model_id != expected_model_id:
        raise ValueError("Unexpected model metadata")
    if (
        expected_prompt_version is not None
        and card.prompt_version != expected_prompt_version
    ):
        raise ValueError("Unexpected prompt metadata")
    index = {reply.id: reply for reply in card.transcript.replies}
    criteria = {criterion.id: criterion for criterion in card.checklist_config.criteria}
    checklist = Checklist(
        source_coverage=SourceCoverage(report.source_coverage),
        rubric_version=card.checklist_config.version,
        items=[
            ChecklistItem(
                id=item.id,
                rubric_version=card.checklist_config.version,
                label=criteria[item.id].title,
                status=ChecklistStatus(item.status),
                evidence=[
                    Evidence(
                        reply_id=ref,
                        role=ReplyRole(index[ref].role),
                        text=index[ref].text,
                    )
                    for ref in dict.fromkeys(item.evidence_ids)
                ],
            )
            for item in report.checklist_for_display
        ],
    )
    category, outcome = _classification(segment, report)
    return ValidatedAnalysisProjection(
        full_report=report,
        metadata=AnalysisMetadata(
            model_id=card.model_id,
            prompt_version=card.prompt_version,
            rubric_version=card.checklist_config.version,
            source_coverage=SourceCoverage(report.source_coverage),
            demo=demo,
        ),
        guideline_snapshot=card.checklist_config,
        checklist_completed_count=report.checklist_completed_count
        if card.schema_version == "skynet.visit-result.v5"
        else sum(item.status == "met" for item in report.checklist_for_display),
        status=(
            StoredAnalysisStatus.NEEDS_REVIEW
            if card.status == "needs_review"
            else StoredAnalysisStatus.COMPLETED
        ),
        checklist=checklist,
        findings=_findings(report),
        category=category,
        outcome=outcome,
        client_feedback=getattr(card.review, "client_feedback", None)
        if card.review
        else None,
    )


class LocalAnalysisAdapter:
    """The caller must explicitly inject a configured transport (no CLI fallback)."""

    def __init__(
        self,
        transport: ModelTransport,
        *,
        config_path: str | Path = DEFAULT_CONFIG,
    ):
        if transport is None or not transport.model_id.strip():
            raise ValueError(
                "An explicitly configured transport with model_id is required"
            )
        self.transport = transport
        self.config_path = config_path

    def analyze(
        self,
        segment: ParsedSegment,
        *,
        visit_id: str,
        shift_id: str,
        checklist_version: str | None = None,
    ) -> ValidatedAnalysisProjection:
        config = load_checklist(self.config_path, checklist_version)
        with TemporaryDirectory(prefix="signal-analysis-") as directory:
            path = Path(directory) / "visit.txt"
            # Serialize normalized replies, preserving their IDs, roles and timing.
            path.write_text(
                transcript_to_txt(segment.normalized_transcript), encoding="utf-8"
            )
            payload = analyze_txt(
                path,
                source_coverage=segment.source_coverage.value,
                visit_id=visit_id,
                shift_id=shift_id,
                config_path=self.config_path,
                checklist_version=config.version,
                transport=self.transport,
                category=cast(Literal["green", "gray", "red"] | None, segment.category),
            )
        return validate_analysis_projection(
            payload,
            segment,
            visit_id=visit_id,
            shift_id=shift_id,
            expected_snapshot=config,
            expected_model_id=self.transport.model_id,
            expected_prompt_version=PROMPT_VERSION,
        )


class TeachingAnalysisAdapter:
    """Exact whole-transcript replay; never infer a grade for unfamiliar input."""

    def __init__(self) -> None:
        self._examples: dict[str, tuple[str, dict[str, Any]]] = {}
        for example in load_examples():
            payload = example["payload"]
            # Validate fixtures too, including all links and display suppression.
            report = TxtAnalysis.from_payload(payload)
            key = canonical_transcript(report.result.transcript)
            self._examples[key] = (example["id"], deepcopy(payload))

    def analyze(
        self,
        segment: ParsedSegment,
        *,
        visit_id: str,
        shift_id: str,
        checklist_version: str | None = None,
    ) -> ValidatedAnalysisProjection:
        key = canonical_transcript(segment.normalized_transcript)
        match = self._examples.get(key)
        if match and (
            checklist_version is None
            or match[1]["result"]["checklist_config"]["version"] == checklist_version
        ):
            example_id, source = match
            payload = deepcopy(source)
            original = {
                name: payload["result"][name]
                for name in ("model_id", "prompt_version", "transcript_id")
            }
            payload["result"].update(
                visit_id=visit_id,
                shift_id=shift_id,
                model_id=DEMO_MODEL,
                prompt_version=DEMO_PROMPT,
                transcript=segment.normalized_transcript.model_dump(mode="json"),
                transcript_id=sha256(key.encode()).hexdigest(),
            )
            payload["source_coverage"] = segment.source_coverage.value
            payload["audit"] = {
                "teaching": {
                    "example_id": example_id,
                    "mode": "exact_full_transcript_replay",
                    "original_metadata": original,
                }
            }
        else:
            try:
                config = load_checklist(DEFAULT_CONFIG, checklist_version)
            except (ValueError, KeyError):
                raise ImportSourceError(
                    422, "unknown_checklist", "Неизвестная версия методички."
                ) from None
            card: dict[str, Any] = {
                "schema_version": "skynet.visit-result.v4",
                "visit_id": visit_id,
                "shift_id": shift_id,
                "transcript_id": sha256(key.encode()).hexdigest(),
                "model_id": UNMATCHED_MODEL,
                "prompt_version": DEMO_PROMPT,
                "checklist_config": config.model_dump(mode="json"),
                "transcript": segment.normalized_transcript.model_dump(mode="json"),
                "routing": None,
                "review": None,
                "status": "needs_review",
                "coverage_verification": "not_verified",
                "tariff_verification": "not_verified",
            }
            payload = {
                "schema_version": "skynet.txt-analysis.v1",
                "source_coverage": segment.source_coverage.value,
                "result": card,
                "audit": {
                    "teaching": {"mode": "unmatched", "inference_performed": False}
                },
            }
        card = payload["result"]
        payload["visit_facts"] = visit_facts(card)
        display, flags = project_checklist(card, payload["source_coverage"])
        payload["checklist_for_display"] = display
        payload["coaching_flags"] = flags
        return validate_analysis_projection(
            payload,
            segment,
            visit_id=visit_id,
            shift_id=shift_id,
            expected_model_id=card["model_id"],
            expected_prompt_version=DEMO_PROMPT,
            demo=True,
        )
