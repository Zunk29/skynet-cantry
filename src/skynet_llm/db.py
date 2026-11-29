"""SQLAlchemy storage for visits, analyses, findings and scheduled summaries."""

from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    select,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column
from sqlalchemy.types import TypeDecorator

ID = BigInteger().with_variant(Integer, "sqlite")
DOCUMENT = JSON(none_as_null=True).with_variant(JSONB(none_as_null=True), "postgresql")


class UTCDateTime(TypeDecorator):
    """Require aware datetimes and retain UTC instants on both database dialects."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is not None:
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError("Timestamps must include a timezone")
            return value.astimezone(UTC)
        return None

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return (
            value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
        )


class Base(DeclarativeBase):
    pass


class Manager(Base):
    __tablename__ = "managers"
    id: Mapped[int] = mapped_column(
        ID, primary_key=True, comment="Внутренний ID менеджера; генерируется БД."
    )
    external_id: Mapped[str | None] = mapped_column(
        String,
        unique=True,
        comment="ID учётной записи во внешнем сервисе; NULL, если ещё не связан.",
    )
    name: Mapped[str] = mapped_column(
        Text, comment="Непустое отображаемое имя менеджера."
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        default=True,
        server_default="true",
        comment="true — работает; false — отключён, история сохраняется.",
    )
    __table_args__ = (
        CheckConstraint("trim(name) <> ''", name="manager_name_nonempty"),
    )


class Location(Base):
    __tablename__ = "locations"
    id: Mapped[int] = mapped_column(
        ID, primary_key=True, comment="Внутренний ID территории."
    )
    settlement: Mapped[str] = mapped_column(
        Text, comment="Непустое название населённого пункта; ввод менеджера."
    )
    district: Mapped[str | None] = mapped_column(
        Text, comment="Район; NULL, если не указан. Это место офиса, не адрес клиента."
    )
    __table_args__ = (
        CheckConstraint("trim(settlement) <> ''", name="settlement_nonempty"),
    )


class WorkSession(Base):
    __tablename__ = "work_sessions"
    id: Mapped[int] = mapped_column(
        ID, primary_key=True, comment="ID работы менеджера в конкретном месте."
    )
    manager_id: Mapped[int] = mapped_column(
        ForeignKey("managers.id"),
        index=True,
        comment="FK managers.id; менеджер этой сессии.",
    )
    location_id: Mapped[int] = mapped_column(
        ForeignKey("locations.id"),
        index=True,
        comment="FK locations.id; территория сессии.",
    )
    mobile_office_id: Mapped[str] = mapped_column(
        Text, comment="Непустой код мобильного офиса из настроек сервиса."
    )
    started_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), comment="Начало сессии; datetime с часовым поясом."
    )
    ended_at: Mapped[datetime | None] = mapped_column(
        UTCDateTime(), comment="Конец сессии >= начала; NULL, пока открыта."
    )
    __table_args__ = (
        CheckConstraint("trim(mobile_office_id) <> ''", name="office_nonempty"),
        CheckConstraint(
            "ended_at IS NULL OR ended_at >= started_at", name="session_interval"
        ),
    )


class Dialogue(Base):
    __tablename__ = "dialogues"
    id: Mapped[int] = mapped_column(
        ID, primary_key=True, comment="ID одного визита / диалога."
    )
    work_session_id: Mapped[int] = mapped_column(
        ForeignKey("work_sessions.id"),
        index=True,
        comment="FK work_sessions.id; фиксирует менеджера и место визита.",
    )
    source_message_id: Mapped[str] = mapped_column(
        Text,
        unique=True,
        comment="Непустой уникальный ключ исходного диалога, с префиксом источника. Повторная доставка не создаёт копию.",
    )
    occurred_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        comment="Время визита от источника; не время анализа. Обязателен часовой пояс.",
    )
    received_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        server_default=func.now(),
        comment="Время сохранения в БД; автоматически.",
    )
    category: Mapped[str | None] = mapped_column(
        String,
        comment="green / gray / red; категория источника, если передана, иначе маршрута. NULL до установления категории.",
    )
    outcome: Mapped[str] = mapped_column(
        String,
        comment="application_created / application_declined / contract_termination / other / undetermined. Расторжение означает тип обращения, не подтверждение CRM.",
    )
    external_client_id: Mapped[str | None] = mapped_column(
        Text, comment="Внешний ID клиента; NULL, если неизвестен. Не генерируется LLM."
    )
    external_application_id: Mapped[str | None] = mapped_column(
        Text,
        comment="Подтверждённый внешний ID заявки от источника; NULL без него. Не равен номеру, извлечённому из речи.",
    )
    transcript: Mapped[str] = mapped_column(
        Text,
        comment="Непустой исходный текст с разделением на спикеров; сохраняется без пересказа.",
    )
    replies: Mapped[list] = mapped_column(
        DOCUMENT,
        comment="JSON-массив нормализованных реплик: id, role, text, start_ms, end_ms. ID сохраняют связь с цитатами.",
    )
    __table_args__ = (
        CheckConstraint(
            "trim(source_message_id) <> '' AND trim(transcript) <> ''",
            name="dialogue_nonempty",
        ),
        CheckConstraint(
            "category IS NULL OR category IN ('green','gray','red')",
            name="dialogue_category",
        ),
        CheckConstraint(
            "outcome IN ('application_created','application_declined','contract_termination','other','undetermined')",
            name="dialogue_outcome",
        ),
        CheckConstraint(
            "outcome = 'undetermined' OR (category IS NOT NULL AND ((category = 'green' AND outcome = 'application_created') OR (category = 'gray' AND outcome = 'other') OR (category = 'red' AND outcome IN ('application_declined','contract_termination'))))",
            name="category_outcome_match",
        ),
    )


class DialogueAnalysis(Base):
    __tablename__ = "dialogue_analyses"
    id: Mapped[int] = mapped_column(
        ID, primary_key=True, comment="ID результата анализа."
    )
    dialogue_id: Mapped[int] = mapped_column(
        ForeignKey("dialogues.id"),
        unique=True,
        comment="FK dialogues.id; один принятый результат на диалог.",
    )
    status: Mapped[str] = mapped_column(
        String,
        comment="completed — результат согласован; needs_review — неопределённость / сбой анализа. Не бизнес-результат визита.",
    )
    checklist_completed_count: Mapped[int | None] = mapped_column(
        Integer,
        comment="Число met из ответа LLM, проверенное по возвращённым пунктам. 0 допустим; NULL, если анализа нет. partial не считается выполненным.",
    )
    report: Mapped[dict] = mapped_column(
        DOCUMENT,
        comment="Полный проверенный TxtAnalysis JSON: result, checklist_for_display, coaching_flags, audit, source_coverage. Не заменяется только текстом выжимки.",
    )
    client_feedback: Mapped[dict | None] = mapped_column(
        DOCUMENT,
        comment="JSON ClientFeedback: question_ids, answer_ids, answer_quote; NULL — вопрос не обнаружен. Пустой answer_ids и NULL-цитата — вопрос есть, ответа нет.",
    )
    model_name: Mapped[str] = mapped_column(Text, comment="ID модели из результата.")
    prompt_version: Mapped[str] = mapped_column(
        Text, comment="Версия промпта из результата."
    )
    guideline_snapshot: Mapped[dict] = mapped_column(
        DOCUMENT,
        comment="Полный checklist_config: version и criteria, а не только название версии.",
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        server_default=func.now(),
        comment="Время сохранения результата; автоматически. Не время визита.",
    )
    __table_args__ = (
        CheckConstraint(
            "status IN ('completed','needs_review')", name="analysis_status"
        ),
        CheckConstraint(
            "checklist_completed_count IS NULL OR checklist_completed_count >= 0",
            name="checklist_count_nonnegative",
        ),
        CheckConstraint(
            "status <> 'completed' OR checklist_completed_count IS NOT NULL",
            name="completed_has_count",
        ),
    )


class Finding(Base):
    __tablename__ = "analysis_findings"
    id: Mapped[int] = mapped_column(
        ID,
        primary_key=True,
        comment="ID отдельной находки; несколько на диалог допустимы.",
    )
    analysis_id: Mapped[int] = mapped_column(
        ForeignKey("dialogue_analyses.id"),
        index=True,
        comment="FK dialogue_analyses.id; источник находки.",
    )
    kind: Mapped[str] = mapped_column(
        String,
        comment="manager_error / client_problem; не смешивать ошибку сотрудника и проблему клиента.",
    )
    title: Mapped[str] = mapped_column(
        Text, comment="Название критерия или темы проблемы, непустое."
    )
    description: Mapped[str] = mapped_column(
        Text, comment="Описание из анализа, не новая генерация при сохранении."
    )
    recommendation: Mapped[str | None] = mapped_column(
        Text,
        comment="Рекомендация из отчёта; NULL при отсутствии. Общая рекомендация не приписывается автоматически каждой ошибке.",
    )
    guideline_item: Mapped[str | None] = mapped_column(
        Text,
        comment="ID пункта методички для manager_error; NULL для проблемы клиента.",
    )
    evidence_ids: Mapped[list] = mapped_column(
        DOCUMENT,
        comment="JSON-массив всех ID опорных реплик. [] допустим для отсутствующего действия.",
    )
    evidence_quotes: Mapped[list] = mapped_column(
        DOCUMENT,
        comment="JSON-массив {reply_id, role, text}; дословные полные опорные реплики из этого диалога.",
    )
    evidence_basis: Mapped[str] = mapped_column(
        String,
        comment="explicit_feedback / explicit_statement / absence_in_transcript; источник доказательств.",
    )
    verification_state: Mapped[str] = mapped_column(
        String,
        comment="unverified — замечание модели; reported — проблема прямо озвучена клиентом. Не означает подтверждение внешних фактов.",
    )
    __table_args__ = (
        CheckConstraint(
            "kind IN ('manager_error','client_problem')", name="finding_kind"
        ),
        CheckConstraint("trim(title) <> ''", name="finding_title_nonempty"),
        CheckConstraint(
            "evidence_basis IN ('explicit_feedback','explicit_statement','absence_in_transcript')",
            name="finding_basis",
        ),
        CheckConstraint(
            "verification_state IN ('unverified','reported')",
            name="finding_verification",
        ),
    )


class Summary(Base):
    __tablename__ = "summaries"
    id: Mapped[int] = mapped_column(
        ID, primary_key=True, comment="ID ежедневной / еженедельной выжимки."
    )
    type: Mapped[str] = mapped_column(
        String, comment="manager_daily / location_weekly."
    )
    manager_id: Mapped[int | None] = mapped_column(
        ForeignKey("managers.id"),
        comment="FK managers.id; обязателен только для manager_daily, иначе NULL.",
    )
    location_id: Mapped[int | None] = mapped_column(
        ForeignKey("locations.id"),
        comment="FK locations.id; обязателен только для location_weekly, иначе NULL.",
    )
    period_start: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        comment="Включённое начало периода, граница календаря Europe/Moscow.",
    )
    period_end: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        comment="Исключённый конец периода, больше начала. Фильтрация по occurred_at.",
    )
    status: Mapped[str] = mapped_column(
        String, comment="pending / processing / completed / failed."
    )
    content: Mapped[dict | None] = mapped_column(
        DOCUMENT,
        comment="JSON-объект результата LLM-выжимки; обязателен для completed, иначе может быть NULL.",
    )
    model_name: Mapped[str] = mapped_column(Text, comment="ID модели выжимки.")
    prompt_version: Mapped[str] = mapped_column(Text, comment="Версия промпта выжимки.")
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        server_default=func.now(),
        comment="Время создания задания, автоматически.",
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        UTCDateTime(),
        comment="Время завершения; обязательно для completed, иначе NULL.",
    )
    error_message: Mapped[str | None] = mapped_column(
        Text, comment="Описание ошибки без секретов; обязательно для failed."
    )
    __table_args__ = (
        CheckConstraint(
            "type IN ('manager_daily','location_weekly')", name="summary_type"
        ),
        CheckConstraint(
            "status IN ('pending','processing','completed','failed')",
            name="summary_status",
        ),
        CheckConstraint("period_end > period_start", name="summary_interval"),
        CheckConstraint(
            "(type='manager_daily' AND manager_id IS NOT NULL AND location_id IS NULL) OR (type='location_weekly' AND location_id IS NOT NULL AND manager_id IS NULL)",
            name="summary_target",
        ),
        CheckConstraint(
            "status <> 'completed' OR (content IS NOT NULL AND completed_at IS NOT NULL)",
            name="summary_completion",
        ),
        CheckConstraint(
            "status <> 'failed' OR error_message IS NOT NULL", name="summary_error"
        ),
        UniqueConstraint(
            "type",
            "manager_id",
            "period_start",
            "period_end",
            name="manager_summary_period",
        ),
        UniqueConstraint(
            "type",
            "location_id",
            "period_start",
            "period_end",
            name="location_summary_period",
        ),
    )


class SummarySource(Base):
    __tablename__ = "summary_sources"
    summary_id: Mapped[int] = mapped_column(
        ForeignKey("summaries.id"),
        primary_key=True,
        comment="FK summaries.id; часть составного PK.",
    )
    analysis_id: Mapped[int] = mapped_column(
        ForeignKey("dialogue_analyses.id"),
        primary_key=True,
        index=True,
        comment="FK dialogue_analyses.id; часть PK. Точный источник выжимки.",
    )


Index("dialogues_session_time", Dialogue.work_session_id, Dialogue.occurred_at)
Index(
    "location_name_unique",
    Location.settlement,
    func.coalesce(Location.district, ""),
    unique=True,
)

# PostgreSQL enforces JSON container types as well as the Python input contract.
for table, column, kind in (
    (Dialogue, "replies", "array"),
    (DialogueAnalysis, "report", "object"),
    (DialogueAnalysis, "client_feedback", "object"),
    (DialogueAnalysis, "guideline_snapshot", "object"),
    (Finding, "evidence_ids", "array"),
    (Finding, "evidence_quotes", "array"),
    (Summary, "content", "object"),
):
    table.__table__.append_constraint(
        CheckConstraint(
            f"jsonb_typeof({column}) = '{kind}'",
            name=f"{table.__tablename__}_{column}_type",
        ).ddl_if(dialect="postgresql")
    )


def store_analysis(
    session: Session,
    payload: dict,
    *,
    work_session_id: int,
    source_message_id: str,
    occurred_at: datetime,
    transcript: str,
    category: str | None = None,
    external_client_id: str | None = None,
    external_application_id: str | None = None,
) -> DialogueAnalysis:
    """Validate and flush one visit atomically inside the caller's transaction."""
    from .presentation import TxtAnalysis

    validated = TxtAnalysis.from_payload(payload)
    payload = validated.model_dump(mode="json")
    card = payload["result"]
    if card["schema_version"] != "skynet.visit-result.v5":
        raise ValueError(
            "Only v5 results can be stored; historical cards remain readable"
        )
    if occurred_at.tzinfo is None or occurred_at.utcoffset() is None:
        raise ValueError("occurred_at must include a timezone")
    work = session.get(WorkSession, work_session_id)
    if work is None:
        raise ValueError("Unknown work session")
    start = work.started_at
    end = work.ended_at
    if occurred_at < start or (end is not None and occurred_at >= end):
        raise ValueError("Visit is outside the work session")
    from .agent import parse_consultation

    if parse_consultation(transcript).model_dump(mode="json") != card["transcript"]:
        raise ValueError("Transcript does not match the analysed replies")
    decision = (card["routing"] or {}).get("decision", {})
    state = decision.get("status")
    if state == "submitted":
        inferred, outcome = "green", "application_created"
    elif state == "contract_termination":
        inferred, outcome = "red", "contract_termination"
    elif decision.get("outcome") == "declined":
        inferred, outcome = "red", "application_declined"
    elif state == "not_submitted":
        inferred, outcome = "gray", "other"
    else:
        inferred, outcome = None, "undetermined"
    if category is not None and category not in {"green", "gray", "red"}:
        raise ValueError("Unknown dialogue category")
    if category is not None and inferred is not None and category != inferred:
        raise ValueError("Source category conflicts with the analysed outcome")
    supplied_category = payload.get("category")
    if (
        supplied_category is not None
        and category is not None
        and supplied_category != category
    ):
        raise ValueError("Stored category conflicts with source category in payload")
    category = category or supplied_category or inferred
    if inferred is not None and category != inferred:
        raise ValueError("Payload category conflicts with analysed outcome")
    existing = session.scalar(
        select(Dialogue).where(Dialogue.source_message_id == source_message_id)
    )
    if existing is not None:
        # shortcut: saved results are immutable; add attempt history when background retries are introduced.
        old = session.scalar(
            select(DialogueAnalysis).where(DialogueAnalysis.dialogue_id == existing.id)
        )
        if (
            old is not None
            and old.report == payload
            and existing.work_session_id == work_session_id
            and existing.transcript == transcript
            and existing.category == category
            and existing.external_client_id == external_client_id
            and existing.external_application_id == external_application_id
            and existing.occurred_at == occurred_at
        ):
            return old
        raise ValueError(
            "Source message already exists with different data; no overwrite"
        )
    dialogue = Dialogue(
        work_session_id=work_session_id,
        source_message_id=source_message_id,
        occurred_at=occurred_at,
        category=category,
        outcome=outcome,
        external_client_id=external_client_id,
        external_application_id=external_application_id,
        transcript=transcript,
        replies=card["transcript"]["replies"],
    )
    session.add(dialogue)
    session.flush()
    review = card["review"]
    analysis = DialogueAnalysis(
        dialogue_id=dialogue.id,
        status="completed" if card["status"] == "reviewed" else "needs_review",
        checklist_completed_count=payload["checklist_completed_count"],
        report=payload,
        client_feedback=review.get("client_feedback") if review else None,
        model_name=card["model_id"],
        prompt_version=card["prompt_version"],
        guideline_snapshot=card["checklist_config"],
    )
    session.add(analysis)
    session.flush()
    if review is None:
        return analysis
    replies = {r["id"]: r for r in card["transcript"]["replies"]}
    titles = {c["id"]: c["title"] for c in card["checklist_config"]["criteria"]}
    for item in payload["checklist_for_display"]:
        if item["status"] not in {"partial", "missed"}:
            continue
        refs = item["evidence_ids"]
        session.add(
            Finding(
                analysis_id=analysis.id,
                kind="manager_error",
                title=titles[item["id"]],
                description=item["finding"],
                guideline_item=item["id"],
                evidence_ids=refs,
                evidence_quotes=[
                    {
                        "reply_id": ref,
                        "role": replies[ref]["role"],
                        "text": replies[ref]["text"],
                    }
                    for ref in refs
                ],
                evidence_basis="explicit_statement"
                if refs
                else "absence_in_transcript",
                verification_state="unverified",
            )
        )
    feedback = review.get("client_feedback")
    feedback_ids = set(feedback["answer_ids"]) if feedback else set()
    for problem in review["client_problems"]:
        refs = problem["visitor_ids"]
        session.add(
            Finding(
                analysis_id=analysis.id,
                kind="client_problem",
                title=problem["topic"],
                description=problem["description"],
                evidence_ids=refs,
                evidence_quotes=[
                    {
                        "reply_id": ref,
                        "role": replies[ref]["role"],
                        "text": replies[ref]["text"],
                    }
                    for ref in refs
                ],
                evidence_basis="explicit_feedback"
                if feedback_ids.intersection(refs)
                else "explicit_statement",
                verification_state="reported",
            )
        )
    session.flush()
    return analysis


def store_summary(
    session: Session, summary: Summary, analysis_ids: list[int]
) -> Summary:
    """Save a summary with checked scope, visit period and exact source analyses."""
    if summary.id is not None:
        raise ValueError("Existing summaries cannot be overwritten")
    if len(set(analysis_ids)) != len(analysis_ids):
        raise ValueError("Summary sources must be unique")
    for boundary in (summary.period_start, summary.period_end):
        if boundary.tzinfo is None or boundary.utcoffset() is None:
            raise ValueError("Summary period requires a timezone")
    if summary.period_end <= summary.period_start:
        raise ValueError("Summary period must be nonempty")
    if not (
        summary.type == "manager_daily"
        and summary.manager_id is not None
        and summary.location_id is None
        or summary.type == "location_weekly"
        and summary.location_id is not None
        and summary.manager_id is None
    ):
        raise ValueError("Summary must have exactly its designated target")
    rows = session.execute(
        select(DialogueAnalysis, Dialogue, WorkSession)
        .join(Dialogue, DialogueAnalysis.dialogue_id == Dialogue.id)
        .join(WorkSession, Dialogue.work_session_id == WorkSession.id)
        .where(DialogueAnalysis.id.in_(analysis_ids))
    ).all()
    if len(rows) != len(analysis_ids):
        raise ValueError("Unknown summary source")
    for analysis, dialogue, work in rows:
        if (
            analysis.status != "completed"
            or not summary.period_start <= dialogue.occurred_at < summary.period_end
        ):
            raise ValueError(
                "Summary sources must be completed visits inside the period"
            )
        if (
            summary.type == "manager_daily"
            and work.manager_id != summary.manager_id
            or summary.type == "location_weekly"
            and work.location_id != summary.location_id
        ):
            raise ValueError("Summary source belongs to another manager or territory")
    session.add(summary)
    session.flush()
    session.add_all(
        SummarySource(summary_id=summary.id, analysis_id=key) for key in analysis_ids
    )
    session.flush()
    return summary
