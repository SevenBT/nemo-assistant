"""Durable markers for cross-resource note operations.

SQLite and the Markdown vault cannot share a transaction.  The journal keeps a
small recoverable marker while a note operation spans both resources.  The
normal sync pass remains the source of recovery for note files, while purge
operations have enough metadata to finish deleting a database row after the
trash file has already been removed.
"""

from __future__ import annotations

import json
import os
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Iterator
from uuid import uuid4


class NoteOperationJournal:
    """Persist one JSON marker per in-flight note operation."""

    def __init__(self, directory: Path | str):
        self.root = Path(directory) / ".nemo-note-operations"

    @contextmanager
    def operation(self, name: str, **details) -> Iterator[None]:
        operation_id = self.begin(name, details)
        try:
            yield
        except Exception:
            raise
        else:
            self.complete(operation_id)

    def begin(self, name: str, details: dict) -> str:
        operation_id = uuid4().hex
        payload = {
            "id": operation_id,
            "name": name,
            "created_at": datetime.now().isoformat(),
            "details": details,
        }
        self.root.mkdir(parents=True, exist_ok=True)
        self._write(self.root / f"{operation_id}.json", payload)
        return operation_id

    def complete(self, operation_id: str) -> None:
        (self.root / f"{operation_id}.json").unlink(missing_ok=True)

    def pending(self) -> list[dict]:
        if not self.root.is_dir():
            return []
        records = []
        for path in sorted(self.root.glob("*.json")):
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if isinstance(record, dict) and isinstance(record.get("details"), dict):
                records.append(record)
        return records

    def clear_all(self) -> None:
        self.clear_except(set())

    def clear_except(self, operation_ids: set[str]) -> None:
        if not self.root.is_dir():
            return
        for path in self.root.glob("*.json"):
            if path.stem not in operation_ids:
                path.unlink(missing_ok=True)

    @staticmethod
    def _write(path: Path, payload: dict) -> None:
        temporary = path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(temporary, path)
