"""Crash-safe JSON persistence shared by every save path in PawPal.

Both manual edits in the UI and AI-approved schedule changes go through
``atomic_write_json``, so a failed write can never leave ``data.json``
truncated or half-written.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path


def atomic_write_json(path: str | os.PathLike[str], payload: object) -> None:
    """Serialize ``payload`` to a temp sibling, fsync it, then atomically replace ``path``.

    Serialization happens before the target is touched, so a ``TypeError`` or
    ``ValueError`` (e.g. a non-serializable value or NaN) leaves the original
    file intact. The temp file is removed on any failure.
    """
    target = Path(os.fspath(path))
    parent = target.parent if str(target.parent) else Path(".")
    parent.mkdir(parents=True, exist_ok=True)
    temp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as stream:
            temp_name = stream.name
            json.dump(payload, stream, indent=2, ensure_ascii=False, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, target)
        temp_name = None
    finally:
        if temp_name is not None:
            try:
                os.unlink(temp_name)
            except OSError:
                pass


def backup_corrupt_file(path: str | os.PathLike[str]) -> Path:
    """Copy an unreadable data file aside so a later save cannot destroy it.

    Returns the backup path (``<name>.corrupt-<UTC timestamp>``).
    """
    source = Path(os.fspath(path))
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = source.with_name(f"{source.name}.corrupt-{stamp}")
    shutil.copy2(source, backup)
    return backup
