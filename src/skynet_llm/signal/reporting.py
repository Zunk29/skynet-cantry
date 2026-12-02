"""Pure report assembly. The phase-B service must authorize inputs beforehand."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from . import dto
from .metrics import (
    ReportInputs,
    SourceState,
    calculate_commercial,
    calculate_focus,
    calculate_quality,
    calculate_topics,
    combine_sources,
    require_utc,
    select_dialogues,
)


def moscow_period(first: date, last: date | None = None) -> dto.Period:
    """Inclusive calendar dates -> half-open UTC period; never server-local time."""
    last = last or first
    if last < first:
        raise ValueError("last date precedes first date")
    zone = ZoneInfo("Europe/Moscow")
    return dto.Period(
        start=datetime.combine(first, time.min, zone).astimezone(timezone.utc),
        end=datetime.combine(last + timedelta(days=1), time.min, zone).astimezone(
            timezone.utc
        ),
    )


def build_overview(
    scope: dto.Scope, period: dto.Period, as_of: datetime, inputs: ReportInputs
) -> dto.Overview:
    """Build an M01 DTO from an authorized snapshot, without I/O or side effects."""
    require_utc(as_of)
    dialogues = select_dialogues(inputs, period, as_of)
    ids = {dialogue.id for dialogue in dialogues}
    commercial = calculate_commercial(dialogues, inputs, as_of)
    return dto.Overview(
        scope=scope.model_copy(deep=True),
        period=period.model_copy(deep=True),
        as_of=as_of,
        source="production",
        sales=commercial.sales,
        losses=commercial.losses,
        existing_client_topics=calculate_topics(dialogues, inputs),
        quality=calculate_quality(
            tuple(
                observation
                for observation in inputs.quality
                if observation.dialogue_id in ids
            ),
            inputs.criterion_mapping,
        ),
        focus=calculate_focus(dialogues, commercial.lost_dialogue_ids),
    )


def build_loss_evidence(
    period: dto.Period,
    as_of: datetime,
    inputs: ReportInputs,
    *,
    reason_code: str | None = None,
    kind: dto.LossKind | None = None,
) -> dto.LossEvidenceList:
    """Use precisely the overview's cohort/event rules; caller authorizes each call.

    No cursor is generated here. An HTTP service may paginate this deterministic
    selection after authorization, without changing the report's unit of account.
    """
    dialogues = select_dialogues(inputs, period, as_of)
    result = calculate_commercial(dialogues, inputs, as_of)
    without = result.losses.without_application
    disconnected = result.losses.disconnected
    states = {
        dto.LossKind.WITHOUT_APPLICATION: SourceState(
            without.coverage, without.reason_code
        ),
        dto.LossKind.DISCONNECTED: SourceState(
            disconnected.coverage, disconnected.reason_code
        ),
    }
    source = states[kind] if kind else combine_sources(*states.values())
    return dto.LossEvidenceList(
        items=[
            case.to_dto()
            for case in sorted(
                result.cases, key=lambda c: (c.event_at, c.dialogue_id, c.kind.value)
            )
            if (kind is None or case.kind == kind)
            and (reason_code is None or case.reason_code == reason_code)
        ],
        next_cursor=None,
        coverage=source.coverage,
        reason_code=source.reason_code,
    )
