"""Persist Signal's validated records in the existing SQLAlchemy tables."""

from contextlib import contextmanager
from copy import deepcopy
from datetime import date

from sqlalchemy import Column, String, func, select, text
from sqlalchemy.orm import Session

from skynet_llm import db
from skynet_llm.presentation import TxtAnalysis

from .storage import _TYPES, MemoryRepository


class SignalState(db.Base):
    __tablename__ = "signal_state"
    key = Column(String, primary_key=True, comment="Runtime namespace/key.")
    payload = Column(
        db.DOCUMENT,
        nullable=False,
        comment="Runtime sessions, import checkpoints and repository metadata.",
    )


MODELS = {
    "locations": db.Location,
    "managers": db.Manager,
    "work_sessions": db.WorkSession,
    "dialogues": db.Dialogue,
    "dialogue_analyses": db.DialogueAnalysis,
    "analysis_findings": db.Finding,
    "summaries": db.Summary,
    "summary_sources": db.SummarySource,
}
RECORDS = {table: record for record, table in _TYPES.items()}


class SQLRepository(MemoryRepository):
    """Reuse domain validation inside serialized SQL transactions, never as storage.

    shortcut: snapshots read the small-office dataset; add scoped SQL queries when
    its size makes whole snapshots costly. PostgreSQL serializes writers across
    processes; all eight business tables remain the source of truth.
    """

    def __init__(self, engine):
        super().__init__()
        self.engine = engine
        self._session = None

    def _load(self, session):
        for table, model in MODELS.items():
            values = {}
            for row in session.scalars(select(model)):
                payload = {
                    c.name: getattr(row, c.name) for c in model.__table__.columns
                }
                for key, value in payload.items():
                    if (key == "id" or key.endswith("_id")) and type(value) is int:
                        payload[key] = str(value)
                if table == "dialogue_analyses":
                    payload["report"] = TxtAnalysis.from_payload(payload["report"])
                record = RECORDS[table](**payload)
                key = (
                    (record.summary_id, record.analysis_id)
                    if table == "summary_sources"
                    else record.id
                )
                values[key] = record
            self._tables[table] = values
        state = session.get(SignalState, "repository")
        data = state.payload if state else {}
        self._counters = data.get("counters", {})
        self._finalised_days = {
            (m, date.fromisoformat(d)) for m, d in data.get("finalised_days", [])
        }

    def _flush(self, session, before):
        for table, model in reversed(list(MODELS.items())):
            for key in before[table].keys() - self._tables[table].keys():
                identity = tuple(map(int, key)) if isinstance(key, tuple) else int(key)
                row = session.get(model, identity)
                if row is not None:
                    session.delete(row)
            session.flush()
        for table, model in MODELS.items():
            for key, record in self._tables[table].items():
                if before[table].get(key) == record:
                    continue
                payload = record.model_dump(mode="python")
                columns = model.__table__.columns
                for name in payload:
                    value = payload[name]
                    if isinstance(columns[name].type, db.UTCDateTime):
                        continue
                    if name in {
                        "replies",
                        "report",
                        "client_feedback",
                        "guideline_snapshot",
                        "evidence_ids",
                        "evidence_quotes",
                        "content",
                    }:
                        payload[name] = record.model_dump(mode="json")[name]
                    elif (
                        (name == "id" or name.endswith("_id"))
                        and value is not None
                        and name
                        not in {
                            "external_id",
                            "external_client_id",
                            "external_application_id",
                            "mobile_office_id",
                            "source_message_id",
                        }
                    ):
                        payload[name] = int(value)
                session.merge(model(**payload))
            session.flush()
        session.merge(
            SignalState(
                key="repository",
                payload={
                    "counters": self._counters,
                    "finalised_days": [
                        [m, d.isoformat()] for m, d in self._finalised_days
                    ],
                },
            )
        )

    @contextmanager
    def atomic(self):
        with self.lock:
            if self._session is not None:
                with super().atomic():
                    yield
                return
            with Session(self.engine) as session, session.begin():
                if self.engine.dialect.name == "postgresql":
                    session.execute(text("SELECT pg_advisory_xact_lock(2026112901)"))
                self._session = session
                try:
                    self._load(session)
                    before = deepcopy(self._tables)
                    yield
                    self._flush(session, before)
                finally:
                    self._session = None

    def snapshot(self):
        with self.lock:
            if self._session is not None:
                return super().snapshot()
            with self.atomic():
                return super().snapshot()

    def next_id(self, table):
        with self.atomic():
            # Keep SQLAlchemy's serial sequence and explicit Signal IDs aligned.
            if self.engine.dialect.name == "postgresql":
                model = MODELS[table]
                maximum = self._session.scalar(select(func.max(model.id))) or 0
                sequence = self._session.scalar(
                    text("SELECT pg_get_serial_sequence(:table, 'id')"),
                    {"table": table},
                )
                value = self._session.scalar(
                    text("SELECT nextval(:sequence)"), {"sequence": sequence}
                )
                if value <= maximum:
                    self._session.execute(
                        text("SELECT setval(:sequence, :value)"),
                        {"sequence": sequence, "value": maximum},
                    )
                    value = self._session.scalar(
                        text("SELECT nextval(:sequence)"), {"sequence": sequence}
                    )
                return str(value)
            return super().next_id(table)

    def insert(self, record):
        with self.atomic():
            return super().insert(record)

    def find_dialogue_by_source(self, source_message_id):
        with self.atomic():
            return super().find_dialogue_by_source(source_message_id)

    def state(self, key, default=None):
        with self.lock:
            if self._session is not None:
                value = self._session.get(SignalState, key)
            else:
                with Session(self.engine) as session:
                    value = session.get(SignalState, key)
            return deepcopy(value.payload) if value is not None else deepcopy(default)

    def set_state(self, key, payload):
        with self.lock:
            row = SignalState(key=key, payload=payload)
            if self._session is not None:
                self._session.merge(row)
                return
            with Session(self.engine) as session, session.begin():
                session.merge(row)
