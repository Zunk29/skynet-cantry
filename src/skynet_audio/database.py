"""Bind a captured visit to its real manager's work session and store it once."""

import os
from datetime import datetime, timedelta
from functools import lru_cache

from sqlalchemy import create_engine, or_, select
from sqlalchemy.orm import Session

from skynet_llm.db import (
    Dialogue,
    DialogueAnalysis,
    Manager,
    WorkSession,
    store_analysis,
)


@lru_cache(maxsize=1)
def engine():
    return create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)


def visit_binding(config, capture):
    if not os.getenv("DATABASE_URL"):
        return None
    occurred_at = datetime.fromisoformat(capture["started_at"]) + timedelta(
        seconds=capture.get("start_trigger", {}).get("offset_seconds", 0)
    )
    if occurred_at.tzinfo is None:
        raise ValueError("Capture time requires a timezone")
    source_id = "audio:" + capture["visit_id"]
    with Session(engine()) as session:
        existing = session.scalar(
            select(DialogueAnalysis)
            .join(Dialogue)
            .where(Dialogue.source_message_id == source_id)
        )
        if existing:
            return {"payload": existing.report}
        work = session.scalar(
            select(WorkSession)
            .join(Manager)
            .where(
                Manager.external_id == config.manager_external_id,
                Manager.is_active.is_(True),
                WorkSession.started_at <= occurred_at,
                or_(WorkSession.ended_at.is_(None), WorkSession.ended_at > occurred_at),
            )
            .order_by(WorkSession.started_at.desc())
        )
        if work is None:
            raise ValueError(
                "Open the manager's work session in Signal before recording"
            )
        return {
            "work_session_id": work.id,
            "source_message_id": source_id,
            "occurred_at": occurred_at,
        }


def persist_visit(binding, payload, transcript):
    if binding is None or "payload" in binding:
        return
    with Session(engine()) as session, session.begin():
        store_analysis(session, payload, transcript=transcript, **binding)
