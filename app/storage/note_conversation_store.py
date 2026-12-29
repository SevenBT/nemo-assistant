"""Portable, per-note Agent conversations stored as JSON files in the vault."""

from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path


class NoteConversationStore:
    def __init__(self, vault_root: Path | str):
        self.vault_root = Path(vault_root).expanduser().resolve()
        self._directory = self.vault_root / ".nemo" / "conversations"
        self._lock = threading.RLock()

    def load(self, note_id: int) -> list[dict[str, str]]:
        path = self._path(note_id)
        try:
            with path.open("r", encoding="utf-8") as source:
                data = json.load(source)
        except FileNotFoundError:
            return []
        except (OSError, json.JSONDecodeError):
            return []
        messages = data.get("messages") if isinstance(data, dict) else None
        if not isinstance(messages, list):
            return []
        return [
            kept
            for item in messages
            if (kept := self._sanitize_message(item)) is not None
        ]

    def save(self, note_id: int, messages: list[dict[str, str]]) -> None:
        safe_messages = [
            kept
            for item in messages
            if (kept := self._sanitize_message(item)) is not None
        ]
        path = self._path(note_id)
        with self._lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            descriptor, temporary_name = tempfile.mkstemp(
                prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
            )
            temporary = Path(temporary_name)
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as destination:
                    json.dump({"version": 1, "messages": safe_messages}, destination, ensure_ascii=False, indent=2)
                    destination.write("\n")
                    destination.flush()
                    os.fsync(destination.fileno())
                os.replace(temporary, path)
            except Exception:
                temporary.unlink(missing_ok=True)
                raise

    def clear(self, note_id: int) -> None:
        with self._lock:
            self._path(note_id).unlink(missing_ok=True)

    @staticmethod
    def _sanitize_message(item) -> dict | None:
        if (
            not isinstance(item, dict)
            or item.get("role") not in {"user", "assistant"}
            or not isinstance(item.get("content"), str)
        ):
            return None
        message = {"role": item["role"], "content": item["content"]}
        attachments = item.get("attachments")
        if isinstance(attachments, list):
            kept = []
            for entry in attachments:
                if isinstance(entry, dict):
                    kept.append(dict(entry))
                elif hasattr(entry, "to_dict"):
                    kept.append(entry.to_dict())
            if kept:
                message["attachments"] = kept
        return message

    def _path(self, note_id: int) -> Path:
        if isinstance(note_id, bool) or not isinstance(note_id, int) or note_id <= 0:
            raise ValueError("Note ID must be a positive integer")
        path = self._directory / f"{note_id}.json"
        if not path.resolve(strict=False).is_relative_to(self.vault_root):
            raise ValueError("Conversation path escapes the vault")
        return path
