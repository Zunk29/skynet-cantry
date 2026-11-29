"""Opt-in, validated teaching data for the local CLI; no external providers."""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING

from .analysis import TeachingAnalysisAdapter
from .domain import AnalysisFindingRecord, DialogueAnalysisRecord, GuidelineSnapshot
from .import_sources import parse_upload

if TYPE_CHECKING:
    from .app import Services


def seed_demo_analyses(services: Services) -> None:
    repository = services.data.repository
    adapter = TeachingAnalysisAdapter()
    with repository.atomic():
        snapshot = repository.snapshot()
        existing = {a.dialogue_id for a in snapshot.dialogue_analyses.values()}
        for dialogue in snapshot.dialogues.values():
            if dialogue.id in existing:
                continue
            segment = parse_upload(
                "demo.txt", dialogue.transcript.encode("utf-8"), dialogue.occurred_at
            ).segments[0]
            projection = adapter.analyze(
                segment, visit_id=dialogue.id, shift_id=dialogue.work_session_id
            )
            analysis = DialogueAnalysisRecord(
                id=repository.next_id("dialogue_analyses"),
                dialogue_id=dialogue.id,
                status=projection.status,
                checklist_completed_count=projection.checklist_completed_count,
                report=projection.full_report,
                model_name=projection.metadata.model_id,
                prompt_version=projection.metadata.prompt_version,
                guideline_snapshot=GuidelineSnapshot.model_validate(
                    projection.guideline_snapshot.model_dump()
                ),
                created_at=services.clock.now(),
            )
            findings = [
                AnalysisFindingRecord(
                    id=repository.next_id("analysis_findings"),
                    analysis_id=analysis.id,
                    kind=f.kind,
                    title=f.title,
                    description=f.description,
                    recommendation=f.recommendation,
                    guideline_item=f.guideline_item,
                    evidence_ids=tuple(q.reply_id for q in f.evidence),
                    evidence_quotes=tuple(f.evidence),
                    evidence_basis=f.evidence_basis,
                    verification_state=f.verification_state,
                )
                for f in projection.findings
            ]
            repository.save_analysis(analysis, findings)
    supervisor = next(a for a in services.data.accounts if a.id == "supervisor")
    services.summaries.finalize_daily(supervisor, "1", date(2026, 11, 28))
