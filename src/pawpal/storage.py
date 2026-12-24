"""Where an owner's PawPal data is kept.

Two interchangeable stores implement :class:`OwnerStore`:

* :class:`FileStore` keeps one profile in a local JSON file (``data.json``).
  It is the default for local development and needs no login or database.
* :class:`SqlStore` keeps one profile per signed-in user in a SQL database
  (Postgres in production, SQLite in tests). Each row is keyed by an opaque
  user ID (the identity provider's stable ``sub`` claim), never by email or
  name, so the table holds no direct personal identifiers.

Both stores serialize with ``Owner.to_dict`` / ``Owner.from_dict``, the same
shape the app has always written, so data moves between them unchanged.
Every storage failure surfaces as :class:`StorageError`, a subclass of
``OSError``, so existing save-failure handling (including the rollback in
``apply_approved_changes``) covers the database too.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Protocol

from pawpal.domain import CorruptDataError, Owner


class StorageError(OSError):
    """A profile could not be read from or written to its store."""


class OwnerStore(Protocol):
    def load(self, user_id: str) -> Owner | None:
        """Return the user's saved owner, or None if they have none yet."""
        ...

    def save(self, user_id: str, owner: Owner) -> None:
        """Persist the owner atomically: either fully written or untouched."""
        ...

    def delete(self, user_id: str) -> None:
        """Remove everything stored for this user."""
        ...


class FileStore:
    """One local profile in a JSON file. The user ID is ignored."""

    def __init__(self, path: str | os.PathLike[str] = "data.json") -> None:
        self.path = os.fspath(path)

    def load(self, user_id: str) -> Owner | None:
        return Owner.load_from_json(self.path)

    def save(self, user_id: str, owner: Owner) -> None:
        owner.save_to_json(self.path)

    def delete(self, user_id: str) -> None:
        try:
            os.remove(self.path)
        except FileNotFoundError:
            pass


class SqlStore:
    """One profile per user in a SQL table, accessed through SQLAlchemy.

    The table is created on first use. A save serializes the owner *before*
    opening a transaction, so bad data can never leave a half-written row,
    and it updates-then-inserts inside one transaction (portable across
    Postgres and SQLite, unlike dialect-specific upserts).
    """

    TABLE = "pawpal_owners"
    # Copies of rows the app could not read, kept so no data is ever lost to
    # a bug in a new version. Removed with the user's other data on delete.
    BACKUP_TABLE = "pawpal_owner_backups"

    def __init__(self, engine) -> None:
        import sqlalchemy as sa

        self._sa = sa
        self.engine = engine
        metadata = sa.MetaData()
        self.table = sa.Table(
            self.TABLE,
            metadata,
            sa.Column("user_id", sa.String(255), primary_key=True),
            sa.Column("data", sa.Text, nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
        self.backup_table = sa.Table(
            self.BACKUP_TABLE,
            metadata,
            sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
            sa.Column("user_id", sa.String(255), nullable=False, index=True),
            sa.Column("data", sa.Text, nullable=False),
            sa.Column("backed_up_at", sa.DateTime(timezone=True), nullable=False),
        )
        try:
            metadata.create_all(engine, checkfirst=True)
        except sa.exc.SQLAlchemyError as exc:
            raise StorageError(
                f"The database could not be prepared ({type(exc).__name__})."
            ) from None

    @staticmethod
    def _require_user(user_id: str) -> str:
        if not isinstance(user_id, str) or not user_id.strip():
            raise ValueError("user_id must be a non-empty string.")
        return user_id

    def load(self, user_id: str) -> Owner | None:
        sa = self._sa
        user_id = self._require_user(user_id)
        try:
            with self.engine.connect() as conn:
                raw = conn.execute(
                    sa.select(self.table.c.data).where(self.table.c.user_id == user_id)
                ).scalar_one_or_none()
        except sa.exc.SQLAlchemyError as exc:
            raise StorageError(
                f"Your saved data could not be loaded ({type(exc).__name__})."
            ) from None
        if raw is None:
            return None
        try:
            return Owner.from_dict(json.loads(raw))
        except (json.JSONDecodeError, KeyError, TypeError, ValueError, AttributeError) as exc:
            raise CorruptDataError(
                f"Saved data for this account could not be read ({type(exc).__name__})."
            ) from exc

    def backup(self, user_id: str) -> bool:
        """Copy the user's current row, readable or not, into the backup table.

        Returns False when there is no row to copy. The original row is left
        exactly as it was.
        """
        sa = self._sa
        user_id = self._require_user(user_id)
        try:
            with self.engine.begin() as conn:
                raw = conn.execute(
                    sa.select(self.table.c.data).where(self.table.c.user_id == user_id)
                ).scalar_one_or_none()
                if raw is None:
                    return False
                already_kept = conn.execute(
                    sa.select(self.backup_table.c.id).where(
                        self.backup_table.c.user_id == user_id,
                        self.backup_table.c.data == raw,
                    ).limit(1)
                ).first()
                if already_kept is not None:  # the page retries on every rerun
                    return True
                conn.execute(
                    sa.insert(self.backup_table).values(
                        user_id=user_id, data=raw, backed_up_at=datetime.now(timezone.utc)
                    )
                )
        except sa.exc.SQLAlchemyError as exc:
            raise StorageError(
                f"Your saved data could not be backed up ({type(exc).__name__})."
            ) from None
        return True

    def save(self, user_id: str, owner: Owner) -> None:
        sa = self._sa
        user_id = self._require_user(user_id)
        # Serialize first: a TypeError/ValueError here leaves the database untouched.
        payload = json.dumps(owner.to_dict(), ensure_ascii=False, allow_nan=False)
        now = datetime.now(timezone.utc)

        def write() -> None:
            with self.engine.begin() as conn:
                updated = conn.execute(
                    sa.update(self.table)
                    .where(self.table.c.user_id == user_id)
                    .values(data=payload, updated_at=now)
                ).rowcount
                if not updated:
                    conn.execute(
                        sa.insert(self.table).values(
                            user_id=user_id, data=payload, updated_at=now
                        )
                    )

        try:
            try:
                write()
            except sa.exc.IntegrityError:
                # A concurrent first save (e.g. a second tab) inserted the row
                # between our update and insert; retrying takes the update path.
                write()
        except sa.exc.SQLAlchemyError as exc:
            raise StorageError(
                f"Your changes could not be saved ({type(exc).__name__})."
            ) from None

    def delete(self, user_id: str) -> None:
        sa = self._sa
        user_id = self._require_user(user_id)
        try:
            with self.engine.begin() as conn:
                conn.execute(sa.delete(self.table).where(self.table.c.user_id == user_id))
                conn.execute(
                    sa.delete(self.backup_table).where(self.backup_table.c.user_id == user_id)
                )
        except sa.exc.SQLAlchemyError as exc:
            raise StorageError(
                f"Your data could not be deleted ({type(exc).__name__})."
            ) from None
