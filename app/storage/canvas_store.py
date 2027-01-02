"""Local JSON storage for Drawnix canvas documents."""

from __future__ import annotations

import base64
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
from pathlib import PurePosixPath
import re
import tempfile
import threading
from typing import Any
from uuid import UUID, uuid4

from app.config.runtime_paths import DATA_DIR

logger = logging.getLogger(__name__)

CANVAS_SCHEMA_VERSION = 1
DEFAULT_CANVAS_TITLE = "未命名画布"
MAX_CANVAS_TITLE_LENGTH = 120
MAX_THUMBNAIL_BYTES = 8 * 1024 * 1024
_MAX_THUMBNAIL_EDGE = 2400
_CANVAS_ID_PATTERN = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


@dataclass(slots=True)
class CanvasDocument:
    document_id: str
    title: str
    created_at: str
    updated_at: str
    elements: list[dict[str, Any]] = field(default_factory=list)
    viewport: dict[str, Any] | None = None
    theme: dict[str, Any] | None = None
    conversation: list[dict[str, Any]] = field(default_factory=list)
    assets: list[str] = field(default_factory=list)
    schema_version: int = CANVAS_SCHEMA_VERSION


class CanvasDocumentStore:
    """Persist each canvas as an independently replaceable JSON file."""

    def __init__(self, data_dir: Path | str | None = None):
        self.directory = Path(data_dir) if data_dir is not None else DATA_DIR / "canvases"
        self._lock = threading.RLock()
        self._list_cache: dict[Path, tuple[tuple[int, int, int], CanvasDocument]] = {}

    def create(
        self, title: str = DEFAULT_CANVAS_TITLE, *,
        elements: list[dict[str, Any]] | None = None,
        conversation: list[dict[str, Any]] | None = None,
    ) -> CanvasDocument:
        now = _utc_now()
        document = CanvasDocument(
            document_id=str(uuid4()),
            title=_validate_title(title),
            created_at=now,
            updated_at=now,
            elements=elements if elements is not None else [],
            conversation=conversation if conversation is not None else [],
        )
        return self.save(document)

    def list_documents(self) -> list[CanvasDocument]:
        if not self.directory.is_dir():
            return []
        try:
            with os.scandir(self.directory) as iterator:
                entries = sorted(iterator, key=lambda entry: entry.name)
        except OSError:
            return []

        documents: list[CanvasDocument] = []
        seen: set[Path] = set()
        with self._lock:
            for entry in entries:
                if not entry.name.endswith(".json"):
                    continue
                try:
                    if not entry.is_file():
                        continue
                except OSError:
                    continue
                path = Path(entry.path)
                seen.add(path)
                try:
                    stat = entry.stat()
                    key = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
                    cached = self._list_cache.get(path)
                    if cached is not None and cached[0] == key:
                        documents.append(cached[1])
                        continue
                    document = self._read_path(path)
                    stat = path.stat()
                    self._list_cache[path] = ((stat.st_mtime_ns, stat.st_size, stat.st_ino), document)
                except (OSError, ValueError, json.JSONDecodeError) as exc:
                    self._list_cache.pop(path, None)
                    logger.warning("Skipping invalid canvas document %s: %s", path.name, exc)
                    continue
                documents.append(document)
            for path in list(self._list_cache):
                if path not in seen:
                    self._list_cache.pop(path, None)
        return sorted(documents, key=lambda item: item.updated_at, reverse=True)

    def get(self, document_id: str) -> CanvasDocument | None:
        path = self._path(document_id)
        try:
            return self._read_path(path)
        except FileNotFoundError:
            return None

    def load(self, document_id: str) -> CanvasDocument | None:
        return self.get(document_id)

    def save(self, document: CanvasDocument) -> CanvasDocument:
        _validate_document(document)
        normalize_mind_topics(document.elements)
        with self._lock:
            self.directory.mkdir(parents=True, exist_ok=True)
            path = self._path(document.document_id)
            updated_at = _utc_now()
            data = asdict(document)
            data["updated_at"] = updated_at
            payload = json.dumps(data, ensure_ascii=False, indent=2)
            fd, temporary_path = tempfile.mkstemp(dir=str(self.directory), suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
                    stream.write(payload)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary_path, path)
            except Exception:
                Path(temporary_path).unlink(missing_ok=True)
                raise
            document.updated_at = updated_at
        return document

    def rename(self, document_id: str, title: str) -> CanvasDocument:
        document = self.get(document_id)
        if document is None:
            raise FileNotFoundError(document_id)
        document.title = _validate_title(title)
        return self.save(document)

    def delete(self, document_id: str) -> bool:
        path = self._path(document_id)
        with self._lock:
            try:
                path.unlink()
            except FileNotFoundError:
                return False
            self.discard_thumbnail(document_id)
        return True

    def thumbnail_signature(self, document_id: str) -> tuple[int, int, int] | None:
        try:
            stat = self._path(document_id).with_suffix(".png").stat()
        except (OSError, ValueError):
            return None
        # Include the file identity: atomic replacement can reuse the same
        # timestamp tick and byte size for two different thumbnails.
        return (stat.st_mtime_ns, stat.st_size, stat.st_ino)

    def load_thumbnail(self, document_id: str) -> bytes | None:
        path = self._path(document_id).with_suffix(".png")
        try:
            with path.open("rb") as thumbnail:
                data = thumbnail.read(MAX_THUMBNAIL_BYTES + 1)
        except OSError:
            return None
        return data if _valid_thumbnail(data) else None

    def save_thumbnail(self, document_id: str, data: bytes) -> bool:
        document = self._path(document_id)
        if not _valid_thumbnail(data):
            return False
        temporary = None
        with self._lock:
            if not document.is_file():
                return False
            try:
                with tempfile.NamedTemporaryFile(dir=self.directory, suffix=".tmp", delete=False) as out:
                    temporary = Path(out.name)
                    out.write(data)
                os.replace(temporary, document.with_suffix(".png"))
            except OSError:
                logger.warning("Could not save canvas thumbnail %s", document_id, exc_info=True)
                return False
            finally:
                if temporary is not None:
                    try:
                        temporary.unlink(missing_ok=True)
                    except OSError:
                        logger.debug("Could not remove canvas thumbnail temporary file", exc_info=True)
        return True

    def discard_thumbnail(self, document_id: str) -> None:
        try:
            self._path(document_id).with_suffix(".png").unlink(missing_ok=True)
        except OSError:
            logger.warning("Could not discard canvas thumbnail %s", document_id, exc_info=True)

    def _path(self, document_id: str) -> Path:
        if not isinstance(document_id, str) or not _CANVAS_ID_PATTERN.fullmatch(document_id):
            raise ValueError("Canvas document ID must be a canonical UUID")
        try:
            if str(UUID(document_id)) != document_id:
                raise ValueError("Canvas document ID must be a canonical UUID")
        except ValueError as exc:
            raise ValueError("Canvas document ID must be a canonical UUID") from exc
        return self.directory / f"{document_id}.json"

    def _read_path(self, path: Path) -> CanvasDocument:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Canvas document must be a JSON object")
        document = _document_from_dict(data)
        if path.stem != document.document_id:
            raise ValueError("Canvas document ID does not match its filename")
        if normalize_mind_topics(document.elements):
            try:
                self.save(document)
            except (OSError, TypeError, ValueError) as exc:
                logger.warning("Could not persist legacy canvas topic repair %s: %s", path.name, exc)
        return document


def decode_canvas_thumbnail(value: str) -> bytes | None:
    prefix = "data:image/png;base64,"
    if not isinstance(value, str) or not value.startswith(prefix):
        return None
    encoded = value[len(prefix):]
    if len(encoded) > (MAX_THUMBNAIL_BYTES + 2) // 3 * 4:
        return None
    try:
        data = base64.b64decode(encoded, validate=True)
    except ValueError:
        return None
    return data if _valid_thumbnail(data) else None


def _valid_thumbnail(data: bytes) -> bool:
    if not 24 <= len(data) <= MAX_THUMBNAIL_BYTES or data[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR":
        return False
    width = int.from_bytes(data[16:20], "big")
    height = int.from_bytes(data[20:24], "big")
    return 0 < width <= _MAX_THUMBNAIL_EDGE and 0 < height <= _MAX_THUMBNAIL_EDGE


def _document_from_dict(data: dict[str, Any]) -> CanvasDocument:
    expected_fields = {field.name for field in CanvasDocument.__dataclass_fields__.values()}
    legacy_fields = expected_fields - {"theme"}
    if set(data) == legacy_fields:
        data = {**data, "theme": None}
    elif set(data) != expected_fields:
        raise ValueError("Canvas document fields do not match the supported schema")
    try:
        document = CanvasDocument(**data)
    except TypeError as exc:
        raise ValueError("Canvas document fields do not match the supported schema") from exc
    _validate_document(document)
    return document


def _validate_document(document: CanvasDocument) -> None:
    if not isinstance(document, CanvasDocument):
        raise TypeError("document must be a CanvasDocument")
    if document.schema_version != CANVAS_SCHEMA_VERSION:
        raise ValueError(f"Unsupported canvas schema version: {document.schema_version}")
    if document.document_id != document.document_id.lower():
        raise ValueError("Canvas document ID must be lowercase")
    if not _CANVAS_ID_PATTERN.fullmatch(document.document_id):
        raise ValueError("Canvas document ID must be a canonical UUID")
    _validate_title(document.title)
    if not isinstance(document.created_at, str) or not isinstance(document.updated_at, str):
        raise ValueError("Canvas document timestamps must be strings")
    if not isinstance(document.elements, list) or any(not isinstance(item, dict) for item in document.elements):
        raise ValueError("Canvas elements must be a list of objects")
    if document.viewport is not None and not isinstance(document.viewport, dict):
        raise ValueError("Canvas viewport must be an object or null")
    if document.theme is not None and not isinstance(document.theme, dict):
        raise ValueError("Canvas theme must be an object or null")
    if not isinstance(document.conversation, list) or any(not isinstance(item, dict) for item in document.conversation):
        raise ValueError("Canvas conversation must be a list of objects")
    if not isinstance(document.assets, list):
        raise ValueError("Canvas asset references must be a list of strings")
    for asset in document.assets:
        _validate_asset_reference(asset)


def normalize_mind_topics(elements: list[dict[str, Any]]) -> bool:
    """Convert legacy string mind topics to Plait's Slate paragraph shape."""
    changed = False
    pending = list(reversed(elements))
    while pending:
        element = pending.pop()
        if not isinstance(element, dict):
            continue
        data = element.get("data")
        if (
            element.get("type") in {"mind", "mindmap", "mind_child"}
            and isinstance(data, dict)
            and isinstance(data.get("topic"), str)
        ):
            data["topic"] = {
                "type": "paragraph",
                "children": [{"text": data["topic"]}],
            }
            changed = True
        children = element.get("children")
        if isinstance(children, list):
            pending.extend(reversed(children))
    return changed


def has_legacy_mind_topics(elements: list[dict[str, Any]]) -> bool:
    pending = list(reversed(elements))
    while pending:
        element = pending.pop()
        if not isinstance(element, dict):
            continue
        data = element.get("data")
        if (
            element.get("type") in {"mind", "mindmap", "mind_child"}
            and isinstance(data, dict)
            and isinstance(data.get("topic"), str)
        ):
            return True
        children = element.get("children")
        if isinstance(children, list):
            pending.extend(reversed(children))
    return False


def _validate_asset_reference(asset: str) -> None:
    if not isinstance(asset, str) or not asset:
        raise ValueError("Canvas asset references must be non-empty relative paths")
    path = PurePosixPath(asset)
    if (
        path.is_absolute()
        or path.as_posix() != asset
        or len(path.parts) < 2
        or path.parts[0] != "assets"
        or any(part in {"", ".", ".."} for part in path.parts)
        or "\\" in asset
        or any(ord(character) < 32 for character in asset)
    ):
        raise ValueError("Canvas asset references must stay below the document assets directory")


def _validate_title(title: str) -> str:
    if not isinstance(title, str):
        raise TypeError("Canvas title must be a string")
    normalized = title.strip()
    if not normalized:
        raise ValueError("Canvas title must not be empty")
    if len(normalized) > MAX_CANVAS_TITLE_LENGTH:
        raise ValueError(f"Canvas title must be at most {MAX_CANVAS_TITLE_LENGTH} characters")
    return normalized


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")
