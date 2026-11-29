"""Aware clocks and half-open Moscow calendar intervals."""

from datetime import UTC, date, datetime, time, timedelta
from threading import RLock
from typing import Protocol
from zoneinfo import ZoneInfo

MOSCOW = ZoneInfo("Europe/Moscow")
DEMO_NOW = datetime(2026, 11, 29, 12, tzinfo=UTC)


def aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("An aware datetime is required")
    return value.astimezone(UTC)


def work_date(value: datetime) -> date:
    return aware_utc(value).astimezone(MOSCOW).date()


def day_bounds(value: date) -> tuple[datetime, datetime]:
    start = datetime.combine(value, time(), MOSCOW)
    return start.astimezone(UTC), (start + timedelta(days=1)).astimezone(UTC)


def week_bounds(value: date) -> tuple[datetime, datetime]:
    start, _ = day_bounds(value - timedelta(days=value.weekday()))
    return start, start + timedelta(days=7)


class Clock(Protocol):
    def now(self) -> datetime: ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


class FrozenClock:
    def __init__(self, value: datetime = DEMO_NOW):
        self._lock = RLock()
        self._value = aware_utc(value)

    def now(self) -> datetime:
        with self._lock:
            return self._value

    def set(self, value: datetime) -> None:
        with self._lock:
            self._value = aware_utc(value)

    def advance(self, delta: timedelta) -> datetime:
        with self._lock:
            self._value += delta
            return self._value
