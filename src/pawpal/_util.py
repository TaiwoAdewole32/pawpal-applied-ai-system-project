"""Small dependency-free helpers shared across PawPal modules."""

from __future__ import annotations

from datetime import datetime, time, timezone


def utc_now() -> datetime:
    """Timezone-aware current time in UTC (injectable as a clock in tests)."""
    return datetime.now(timezone.utc)


def iso_utc(value: datetime) -> str:
    """Render a datetime as ISO-8601 UTC with a trailing ``Z``.

    Naive datetimes are assumed to already be UTC.
    """
    if not isinstance(value, datetime):
        raise TypeError("iso_utc() requires a datetime value.")
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def minutes_since_midnight(value: time) -> int:
    """Convert a time of day to minutes since midnight."""
    return value.hour * 60 + value.minute


def hhmm_to_minutes(value: str) -> int:
    """Convert a pre-validated ``HH:MM`` string to minutes since midnight."""
    hours, minutes = value.split(":")
    return int(hours) * 60 + int(minutes)


def intervals_overlap(start_a: int, duration_a: int, start_b: int, duration_b: int) -> bool:
    """True when ``[start_a, start_a+duration_a)`` and ``[start_b, start_b+duration_b)`` intersect."""
    return start_a < start_b + duration_b and start_b < start_a + duration_a
