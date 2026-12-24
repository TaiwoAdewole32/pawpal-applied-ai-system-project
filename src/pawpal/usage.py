"""Daily limits on AI reviews, so a public deployment can't run up AI costs.

Two optional limits, both counted per UTC day:

* ``per_user``: reviews one account may request per day.
* ``per_day``: reviews the whole app may request per day (all users summed),
  a ceiling that protects the AI provider quota or budget.

``None`` means unlimited; local development leaves both unset. A review is
counted when it is *requested*, before any AI call, so repeated clicks or
failing calls cannot get around the limit.

Counts live in :class:`SqlUsageCounter` (the same database as owner data, so
they survive restarts and are shared by every server process) or in
:class:`MemoryUsageCounter` for local file mode. Rows hold only the opaque
account ID, a date and a number.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Protocol

from pawpal.storage import StorageError

# Old counter rows are pruned on write; only today's counts matter.
_KEEP_DAYS = 7


def utc_today() -> date:
    return datetime.now(timezone.utc).date()


@dataclass(frozen=True)
class UsageLimits:
    per_user: int | None = None
    per_day: int | None = None

    @property
    def enabled(self) -> bool:
        return self.per_user is not None or self.per_day is not None

    @staticmethod
    def parse(per_user: str, per_day: str) -> UsageLimits:
        """Build limits from setting strings; blank means unlimited.

        Raises ValueError for anything that isn't a whole number >= 0, so a
        typo can never silently turn the limits off.
        """
        return UsageLimits(_parse_limit(per_user, "per user"), _parse_limit(per_day, "per day"))


def _parse_limit(raw: str, label: str) -> int | None:
    text = (raw or "").strip()
    if not text:
        return None
    if not text.isdigit():
        raise ValueError(f"The AI review limit {label} must be a whole number (got '{text}').")
    return int(text)


class UsageCounter(Protocol):
    def count(self, user_id: str, day: date) -> int: ...

    def total(self, day: date) -> int: ...

    def counts(self, user_id: str, day: date) -> tuple[int, int]:
        """(this user's count, everyone's total) for the day, in one read."""
        ...

    def record(self, user_id: str, day: date) -> None: ...


@dataclass(frozen=True)
class UsageStatus:
    """Today's quota for one user, from a single read of the counter."""

    reason: str | None  # why a new review is blocked, or None if allowed
    remaining: int | None  # reviews this user has left today; None = unlimited


def usage_status(counter: UsageCounter, limits: UsageLimits, user_id: str, day: date) -> UsageStatus:
    user_count, total = counter.counts(user_id, day)
    remaining = None if limits.per_user is None else max(0, limits.per_user - user_count)
    reason = None
    if limits.per_day is not None and total >= limits.per_day:
        reason = (
            "AI review has reached today's limit for everyone using PawPal. "
            "It resets at midnight UTC; normal scheduling still works."
        )
    elif remaining == 0:
        reason = (
            f"You've used all {limits.per_user} of today's AI reviews. They reset "
            "at midnight UTC; normal scheduling still works."
        )
    return UsageStatus(reason, remaining)


def blocked_reason(counter: UsageCounter, limits: UsageLimits, user_id: str, day: date) -> str | None:
    """Why a new review can't run right now, or None if it can."""
    return usage_status(counter, limits, user_id, day).reason


def remaining_for_user(counter: UsageCounter, limits: UsageLimits, user_id: str, day: date) -> int | None:
    return usage_status(counter, limits, user_id, day).remaining


class MemoryUsageCounter:
    """In-process counts for local file mode (reset when the app restarts)."""

    def __init__(self) -> None:
        self._counts: dict[tuple[str, date], int] = {}
        self._lock = threading.Lock()

    def count(self, user_id: str, day: date) -> int:
        with self._lock:
            return self._counts.get((user_id, day), 0)

    def total(self, day: date) -> int:
        with self._lock:
            return sum(n for (_, d), n in self._counts.items() if d == day)

    def counts(self, user_id: str, day: date) -> tuple[int, int]:
        return self.count(user_id, day), self.total(day)

    def record(self, user_id: str, day: date) -> None:
        with self._lock:
            self._counts[(user_id, day)] = self._counts.get((user_id, day), 0) + 1


class SqlUsageCounter:
    """Per-account daily counts in the ``pawpal_ai_usage`` table."""

    TABLE = "pawpal_ai_usage"

    def __init__(self, engine) -> None:
        import sqlalchemy as sa

        self._sa = sa
        self.engine = engine
        metadata = sa.MetaData()
        self.table = sa.Table(
            self.TABLE,
            metadata,
            sa.Column("user_id", sa.String(255), primary_key=True),
            sa.Column("day", sa.Date, primary_key=True),
            sa.Column("count", sa.Integer, nullable=False),
        )
        try:
            metadata.create_all(engine, checkfirst=True)
        except sa.exc.SQLAlchemyError as exc:
            raise StorageError(
                f"The usage table could not be prepared ({type(exc).__name__})."
            ) from None

    def _read(self, statement) -> int:
        try:
            with self.engine.connect() as conn:
                return int(conn.execute(statement).scalar() or 0)
        except self._sa.exc.SQLAlchemyError as exc:
            raise StorageError(
                f"AI review usage could not be checked ({type(exc).__name__})."
            ) from None

    def count(self, user_id: str, day: date) -> int:
        t = self.table
        return self._read(
            self._sa.select(t.c.count).where(t.c.user_id == user_id, t.c.day == day)
        )

    def total(self, day: date) -> int:
        t = self.table
        return self._read(self._sa.select(self._sa.func.sum(t.c.count)).where(t.c.day == day))

    def counts(self, user_id: str, day: date) -> tuple[int, int]:
        """Both numbers in one query: one network round trip, not two."""
        sa, t = self._sa, self.table
        mine = sa.func.sum(sa.case((t.c.user_id == user_id, t.c.count), else_=0))
        statement = sa.select(mine, sa.func.sum(t.c.count)).where(t.c.day == day)
        try:
            with self.engine.connect() as conn:
                user_count, total = conn.execute(statement).one()
        except sa.exc.SQLAlchemyError as exc:
            raise StorageError(
                f"AI review usage could not be checked ({type(exc).__name__})."
            ) from None
        return int(user_count or 0), int(total or 0)

    def record(self, user_id: str, day: date) -> None:
        sa, t = self._sa, self.table

        def increment() -> None:
            with self.engine.begin() as conn:
                updated = conn.execute(
                    sa.update(t)
                    .where(t.c.user_id == user_id, t.c.day == day)
                    .values(count=t.c.count + 1)
                ).rowcount
                if not updated:
                    conn.execute(sa.insert(t).values(user_id=user_id, day=day, count=1))
                conn.execute(sa.delete(t).where(t.c.day < day - timedelta(days=_KEEP_DAYS)))

        try:
            try:
                increment()
            except sa.exc.IntegrityError:
                # Another request created today's row between our update and
                # insert; the row exists now, so the retry's update succeeds.
                increment()
        except sa.exc.SQLAlchemyError as exc:
            raise StorageError(
                f"AI review usage could not be recorded ({type(exc).__name__})."
            ) from None
