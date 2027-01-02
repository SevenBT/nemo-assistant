"""Markdown files and their adjacent assets for a local note vault."""

from __future__ import annotations

import os
import re
import shutil
import tempfile
import threading
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from pathlib import Path, PurePosixPath
from typing import Any, Iterable, Mapping
from urllib.parse import unquote, urlsplit
from uuid import uuid4

import yaml


_TRASH_NAME = ".trash"
_ASSETS_NAME = ".nemo-assets"
_TRANSACTION_PREFIX = ".nemo-transaction-"
class VaultError(ValueError):
    """Base class for invalid vault content or operations."""


class VaultPathError(VaultError):
    """Raised when a path escapes the configured vault."""


class VaultConflictError(VaultError):
    """Raised when a file operation would overwrite existing vault data."""


class VaultFrontmatterError(VaultError):
    """Raised when YAML frontmatter is malformed or has an invalid shape."""


@dataclass(frozen=True)
class VaultNote:
    """A Markdown file and its parsed Nemo metadata.

    ``title`` is derived from the file name. A frontmatter ``title`` is kept as
    a compatibility mirror when writing, but does not override the file name.

    ``id`` is ``None`` for an ordinary Markdown file that has not yet been
    registered in the application's integer ID index. The file store never
    invents IDs. The caller assigns an ID, then writes the note again.
    """

    id: int | None
    path: Path
    title: str
    content: str
    tags: list[str] = field(default_factory=list)
    note_type: str = "note"
    created_at: str | None = None
    updated_at: str | None = None
    priority: str | None = None
    due_date: str | None = None
    recurrence: str | None = None
    is_completed: bool = False
    frontmatter: dict[str, Any] = field(default_factory=dict)


class MarkdownVault:
    """Read and mutate Markdown files below one configured root directory."""

    def __init__(self, root: Path | str):
        self.root = Path(root).expanduser().resolve()
        self._lock = threading.RLock()
        self._last_scan_failures: list[str] = []

    def list_notes(self) -> list[VaultNote]:
        """Recursively read Markdown files, excluding the vault trash."""
        return [self.read(path) for path in self.list_note_paths()]

    @staticmethod
    def _is_link_like(entry) -> bool:
        """Treat symlinks and Windows junctions/directory links as links."""
        if entry.is_symlink():
            return True
        is_junction = getattr(entry, "is_junction", None)
        if is_junction is not None:
            return bool(is_junction())
        isjunction = getattr(os.path, "isjunction", None)
        if isjunction is not None:
            return bool(isjunction(entry.path))
        return False

    def list_note_paths(self) -> list[Path]:
        """List safe Markdown paths without reading their bodies."""
        self._last_scan_failures = []
        if not self.root.is_dir():
            return []

        found: list[tuple[str, Path]] = []
        stack: list[tuple[Path, tuple[str, ...]]] = [(self.root, ())]
        while stack:
            directory, rel_parts = stack.pop()
            try:
                with os.scandir(directory) as entries:
                    scanned = list(entries)
            except OSError:
                self._last_scan_failures.append(
                    PurePosixPath(*rel_parts).as_posix() if rel_parts else ""
                )
                continue
            for entry in scanned:
                name = entry.name
                parts = (*rel_parts, name)
                try:
                    if self._is_link_like(entry):
                        # Never recurse through directory symlinks/junctions; only
                        # regular Markdown targets that stay inside the vault.
                        try:
                            resolved = self._safe_path(entry.path)
                        except (OSError, ValueError, RuntimeError):
                            continue
                        try:
                            if resolved.is_dir() or not resolved.is_file():
                                continue
                        except OSError:
                            continue
                        if resolved.suffix.lower() != ".md":
                            continue
                        if self._excluded_note_parts(parts):
                            continue
                        found.append((PurePosixPath(*parts).as_posix(), resolved))
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        if name == _ASSETS_NAME or name.startswith(_TRANSACTION_PREFIX):
                            continue
                        if not rel_parts and name == _TRASH_NAME:
                            continue
                        stack.append((Path(entry.path), parts))
                        continue
                    if not entry.is_file(follow_symlinks=False) or not name.lower().endswith(".md"):
                        continue
                except OSError:
                    self._last_scan_failures.append(PurePosixPath(*parts).as_posix())
                    continue
                if self._excluded_note_parts(parts):
                    continue
                found.append((PurePosixPath(*parts).as_posix(), Path(entry.path)))
        found.sort(key=lambda pair: pair[0].casefold())
        return [path for _, path in found]

    @staticmethod
    def _excluded_note_parts(parts: tuple[str, ...]) -> bool:
        if parts and parts[0] == _TRASH_NAME:
            return True
        if _ASSETS_NAME in parts:
            return True
        return any(part.startswith(_TRANSACTION_PREFIX) for part in parts)

    def scan(self) -> list[VaultNote]:
        """Compatibility name for recursively scanning the vault."""
        return self.list_notes()

    def list_trash(self) -> list[VaultNote]:
        """Recursively list notes inside the application-managed vault trash."""
        trash_root = self.root / _TRASH_NAME
        if not trash_root.is_dir():
            return []
        notes: list[VaultNote] = []
        for candidate in trash_root.rglob("*.md"):
            try:
                resolved = self._safe_note_path(candidate, allow_trash=True)
                relative = resolved.relative_to(self.root)
            except (OSError, VaultPathError, ValueError):
                continue
            if self._is_trash_relative(relative) and resolved.is_file():
                notes.append(self.read(resolved))
        return sorted(notes, key=lambda note: note.path.stat().st_mtime, reverse=True)

    def find_by_id(self, note_id: int) -> VaultNote | None:
        """Find the unique file carrying ``nemo_id`` or raise on duplicates."""
        self._validate_note_id(note_id)
        matches = [path for path in self.list_note_paths() if _read_frontmatter_id(path) == note_id]
        if len(matches) > 1:
            raise VaultConflictError(f"Vault contains duplicate nemo_id {note_id}")
        return self.read(matches[0]) if matches else None

    def read(self, path: Path | str, *, note_id: int | None = None) -> VaultNote:
        """Read a vault Markdown file without changing its body text."""
        note_path = self._safe_note_path(path, allow_trash=True)
        with note_path.open("r", encoding="utf-8-sig", newline="") as source:
            raw_text = source.read()
        metadata, content = _split_frontmatter(raw_text)

        stored_id = _integer_or_none(metadata.get("nemo_id"), "nemo_id")
        if note_id is not None:
            self._validate_note_id(note_id)
            if stored_id is not None and stored_id != note_id:
                raise VaultConflictError(
                    f"Frontmatter nemo_id {stored_id} does not match supplied ID {note_id}"
                )
            stored_id = note_id

        title = note_path.stem

        tags_value = metadata.get("tags", [])
        if isinstance(tags_value, str):
            tags = [tags_value]
        elif isinstance(tags_value, list):
            tags = [tag for tag in tags_value if isinstance(tag, str)]
        else:
            tags = []

        note_type = metadata.get("note_type", "note")
        if not isinstance(note_type, str) or not note_type.strip():
            note_type = "note"

        return VaultNote(
            id=stored_id,
            path=note_path,
            title=title.strip(),
            content=content,
            tags=tags,
            note_type=note_type,
            created_at=_metadata_text(metadata.get("created")),
            updated_at=_metadata_text(metadata.get("updated")),
            priority=_metadata_text(metadata.get("priority")),
            due_date=_metadata_text(metadata.get("due_date")),
            recurrence=_metadata_text(metadata.get("recurrence")),
            is_completed=_metadata_bool(metadata.get("is_completed")),
            frontmatter=metadata,
        )

    def read_header(self, path: Path | str, *, note_id: int | None = None) -> VaultNote:
        """Read note properties without loading the Markdown body."""
        note_path = self._safe_note_path(path, allow_trash=True)
        metadata = _read_frontmatter(note_path)
        stored_id = _integer_or_none(metadata.get("nemo_id"), "nemo_id")
        if note_id is not None:
            self._validate_note_id(note_id)
            if stored_id is not None and stored_id != note_id:
                raise VaultConflictError(
                    f"Frontmatter nemo_id {stored_id} does not match supplied ID {note_id}"
                )
            stored_id = note_id
        title = note_path.stem
        tags_value = metadata.get("tags", [])
        if isinstance(tags_value, str):
            tags = [tags_value]
        elif isinstance(tags_value, list):
            tags = [tag for tag in tags_value if isinstance(tag, str)]
        else:
            tags = []
        note_type = metadata.get("note_type", "note")
        if not isinstance(note_type, str) or not note_type.strip():
            note_type = "note"
        stat = note_path.stat()
        return VaultNote(
            id=stored_id,
            path=note_path,
            title=title.strip(),
            content="",
            tags=tags,
            note_type=note_type,
            created_at=_metadata_text(metadata.get("created")) or datetime.fromtimestamp(stat.st_ctime).astimezone().isoformat(),
            updated_at=_metadata_text(metadata.get("updated")) or datetime.fromtimestamp(stat.st_mtime).astimezone().isoformat(),
            priority=_metadata_text(metadata.get("priority")),
            due_date=_metadata_text(metadata.get("due_date")),
            recurrence=_metadata_text(metadata.get("recurrence")),
            is_completed=_metadata_bool(metadata.get("is_completed")),
            frontmatter=metadata,
        )

    def write(self, note: VaultNote) -> VaultNote:
        """Atomically write Markdown and managed metadata, retaining other keys."""
        if note.id is None:
            raise VaultError("A registered integer note ID is required before writing")
        self._validate_note_id(note.id)
        if not isinstance(note.content, str):
            raise TypeError("Markdown content must be a string")

        note_path = self._safe_note_path(note.path)
        with self._lock:
            note_path.parent.mkdir(parents=True, exist_ok=True)
            note_path = self._safe_note_path(note_path)
            for existing_path in self.list_note_paths():
                if existing_path != note_path and _read_frontmatter_id(existing_path) == note.id:
                    raise VaultConflictError(f"Vault already contains nemo_id {note.id}")
            metadata: dict[str, Any] = {}
            if note_path.is_file():
                metadata, _ = _read_file_parts(note_path)
            metadata.update(note.frontmatter)
            metadata["nemo_id"] = note.id
            metadata["title"] = note_path.stem
            metadata["tags"] = list(dict.fromkeys(tag.strip() for tag in note.tags if tag.strip()))
            metadata["note_type"] = note.note_type
            metadata["created"] = note.created_at or _metadata_text(metadata.get("created")) or _now()
            metadata["updated"] = note.updated_at or _now()
            _put_optional(metadata, "priority", note.priority)
            _put_optional(metadata, "due_date", note.due_date)
            _put_optional(metadata, "recurrence", note.recurrence)
            if note.note_type == "todo" or note.is_completed:
                metadata["is_completed"] = bool(note.is_completed)
            else:
                metadata.pop("is_completed", None)

            raw_text = _join_frontmatter(metadata, note.content)
            _atomic_write_text(note_path, raw_text)

        return self.read(note_path)

    def create(
        self,
        note_id: int,
        title: str,
        content: str = "",
        *,
        directory: Path | str | None = None,
        tags: Iterable[str] = (),
        note_type: str = "note",
        priority: str | None = None,
        due_date: str | None = None,
        recurrence: str | None = None,
        is_completed: bool = False,
        frontmatter: Mapping[str, Any] | None = None,
    ) -> VaultNote:
        """Create a new Markdown file without overwriting an existing note."""
        self._validate_note_id(note_id)
        with self._lock:
            if self.find_by_id(note_id) is not None:
                raise VaultConflictError(f"Vault already contains nemo_id {note_id}")
            folder = self.root if directory is None else self._safe_path(directory)
            if self._is_trash_path(folder):
                raise VaultPathError("New notes cannot be created inside .trash")
            folder.mkdir(parents=True, exist_ok=True)
            folder = self._safe_path(folder)
            stem = _safe_filename(title)
            target = folder / f"{stem}.md"
            suffix = 2
            while target.exists():
                target = folder / f"{stem} ({suffix}).md"
                suffix += 1
            note = VaultNote(
                id=note_id,
                path=target,
                title=title.strip() or stem,
                content=content,
                tags=list(tags),
                note_type=note_type,
                created_at=_now(),
                updated_at=_now(),
                priority=priority,
                due_date=due_date,
                recurrence=recurrence,
                is_completed=is_completed,
                frontmatter=dict(frontmatter or {}),
            )
            return self.write(note)

    def relative_path(self, path: Path | str) -> str:
        """Return a validated vault-relative POSIX path."""
        resolved = self._safe_path(path)
        return PurePosixPath(*resolved.relative_to(self.root).parts).as_posix()

    def resolve_path(self, relative_path: Path | str) -> Path:
        """Resolve a vault-relative path while rejecting traversal and symlinks out."""
        path = Path(relative_path)
        if path.is_absolute():
            raise VaultPathError("Expected a vault-relative path")
        return self._safe_path(self.root / path)

    def relative_reference(self, source_file: Path | str, target: Path | str) -> str:
        """Return a Markdown-style relative reference between two vault paths."""
        source = self._safe_path(source_file)
        destination = self._safe_path(target)
        return Path(os.path.relpath(destination, source.parent)).as_posix()

    def attachment_directory(self, note_path: Path | str) -> Path:
        """Return the per-note attachment directory after validating its file."""
        note = self.read(note_path)
        if note.id is None:
            raise VaultError("The note must have a nemo_id before saving attachments")
        return self._safe_path(self._asset_directory(note.path, note.id))

    def move(self, source: Path | str, destination: Path | str) -> VaultNote:
        """Move a note and its per-note assets without overwriting vault files."""
        source_path = self._safe_note_path(source)
        destination_path = self._safe_note_path(destination)
        if source_path == destination_path:
            raise VaultConflictError("Source and destination are the same file")
        note = self.read(source_path)
        moves = [(source_path, destination_path)]
        assets = self._asset_directory(source_path, note.id)
        if note.id is not None and assets.is_dir():
            target_assets = self._asset_directory(destination_path, note.id)
            if assets != target_assets:
                moves.append((assets, target_assets))
        with self._lock:
            self._move_transaction(moves)
        self._remove_empty_assets_parent(source_path, note.id)
        return self.read(destination_path)

    def relocate_assets(self, source: Path | str, destination: Path | str, *, note_id: int) -> bool:
        """Move a note's attachment folder after its Markdown file moved externally."""
        self._validate_note_id(note_id)
        source_path = self._safe_note_path(source, allow_trash=True)
        destination_path = self._safe_note_path(destination, allow_trash=True)
        source_assets = self._safe_path(self._asset_directory(source_path, note_id))
        target_assets = self._safe_path(self._asset_directory(destination_path, note_id))
        if source_assets == target_assets or not source_assets.is_dir():
            return False
        if target_assets.exists():
            raise VaultConflictError("The destination already has an attachment folder for this note")
        with self._lock:
            self._move_transaction([(source_assets, target_assets)])
        self._remove_empty_assets_parent(source_path, note_id)
        return True

    def copy(self, source: Path | str, destination: Path | str, *, note_id: int) -> VaultNote:
        """Copy a note and its assets with a new integer ID."""
        self._validate_note_id(note_id)
        source_path = self._safe_note_path(source)
        destination_path = self._safe_note_path(destination)
        if source_path == destination_path:
            raise VaultConflictError("Source and destination are the same file")
        if any(_read_frontmatter_id(path) == note_id for path in self.list_note_paths()):
            raise VaultConflictError(f"Vault already contains nemo_id {note_id}")
        original = self.read(source_path)
        moves = [(source_path, destination_path)]
        source_assets = self._asset_directory(source_path, original.id)
        target_assets = self._asset_directory(destination_path, note_id)
        if original.id is not None and source_assets.is_dir():
            moves.append((source_assets, target_assets))

        with self._lock:
            self._copy_transaction(moves)
            try:
                body = original.content
                if original.id is not None:
                    old_reference = f"{_ASSETS_NAME}/{original.id}/"
                    new_reference = f"{_ASSETS_NAME}/{note_id}/"
                    body = body.replace(old_reference, new_reference)
                copied = replace(
                    original,
                    id=note_id,
                    path=destination_path,
                    content=body,
                    created_at=_now(),
                    updated_at=_now(),
                    frontmatter=dict(original.frontmatter),
                )
                return self.write(copied)
            except Exception:
                for _, target in moves:
                    _remove_path(target)
                raise

    def delete(self, path: Path | str) -> Path:
        """Move a note and its assets into a uniquely named vault trash entry."""
        note_path = self._safe_note_path(path)
        note = self.read(note_path)
        relative = note_path.relative_to(self.root)
        entry = self.root / _TRASH_NAME / uuid4().hex
        trashed_note = entry / relative
        moves = [(note_path, trashed_note)]
        assets = self._asset_directory(note_path, note.id)
        if note.id is not None and assets.is_dir():
            trash_assets = entry / relative.parent / _ASSETS_NAME / str(note.id)
            moves.append((assets, trash_assets))
        with self._lock:
            self._move_transaction(moves)
        self._remove_empty_assets_parent(note_path, note.id)
        return trashed_note

    def restore(self, trash_path: Path | str, *, destination: Path | str | None = None) -> VaultNote:
        """Restore a trashed note to its original path or a specified new path."""
        trashed_note = self._safe_note_path(trash_path, allow_trash=True)
        trash_relative = trashed_note.relative_to(self.root)
        if not self._is_trash_relative(trash_relative) or len(trash_relative.parts) < 3:
            raise VaultPathError("Restore requires a note inside .trash/<entry>/")
        note = self.read(trashed_note)
        if destination is None:
            target = self.root.joinpath(*trash_relative.parts[2:])
        else:
            target = self._safe_note_path(destination)
        moves = [(trashed_note, target)]
        trash_assets = self._asset_directory(trashed_note, note.id)
        if note.id is not None and trash_assets.is_dir():
            moves.append((trash_assets, self._asset_directory(target, note.id)))
        with self._lock:
            self._move_transaction(moves)
        self._remove_empty_assets_parent(trashed_note, note.id)
        return self.read(target)

    def purge(self, trash_path: Path | str) -> bool:
        """Permanently remove a trashed note and its assets."""
        note_path = self._safe_note_path(trash_path, allow_trash=True)
        if not self._is_trash_relative(note_path.relative_to(self.root)):
            raise VaultPathError("Permanent deletion is only allowed inside .trash")
        note = self.read(note_path)
        assets = self._asset_directory(note_path, note.id)
        with self._lock:
            if assets.exists():
                shutil.rmtree(assets)
                self._remove_empty_assets_parent(note_path, note.id)
            note_path.unlink()
        return True

    def write_attachment(
        self,
        note_path: Path | str,
        data: bytes,
        *,
        filename: str | None = None,
    ) -> str:
        """Atomically save an attachment and return its relative Markdown path."""
        if not isinstance(data, bytes):
            raise TypeError("Attachment data must be bytes")
        note_path = self._safe_note_path(note_path)
        with self._lock:
            note = self.read(note_path)
            if note.id is None:
                raise VaultError("The note must have a nemo_id before saving attachments")
            suffix = Path(filename or "").suffix.lower()
            if not re.fullmatch(r"\.[a-z0-9]{1,12}", suffix):
                suffix = ".bin"
            assets = self._asset_directory(note.path, note.id)
            assets.mkdir(parents=True, exist_ok=True)
            assets = self._safe_path(assets)
            asset_path = assets / f"{uuid4().hex}{suffix}"
            _atomic_write_bytes(asset_path, data)
            return self.relative_reference(note.path, asset_path)

    def add_attachment(
        self,
        note_path: Path | str,
        data: bytes,
        *,
        filename: str | None = None,
    ) -> str:
        """Compatibility name for adding a local note attachment."""
        return self.write_attachment(note_path, data, filename=filename)

    def resolve_attachment(self, note_path: Path | str, reference: str) -> Path | None:
        """Resolve a local Markdown image reference, returning only vault files."""
        note = self._safe_note_path(note_path, allow_trash=True)
        if not isinstance(reference, str) or not reference.strip():
            return None
        decoded = unquote(reference.strip()).replace("\\", "/")
        parsed = urlsplit(decoded)
        if parsed.scheme or parsed.netloc:
            return None
        relative = parsed.path
        if not relative:
            return None
        if PurePosixPath(relative).is_absolute() or re.match(r"^[A-Za-z]:", relative):
            raise VaultPathError("Absolute attachment paths are not allowed")
        resolved = self._safe_path(note.parent / Path(*PurePosixPath(relative).parts))
        return resolved if resolved.is_file() else None

    def resolve_asset(self, note_path: Path | str, reference: str) -> Path | None:
        """Compatibility name for resolving a local note asset."""
        return self.resolve_attachment(note_path, reference)

    def _safe_path(self, path: Path | str) -> Path:
        candidate = Path(path).expanduser()
        if not candidate.is_absolute():
            candidate = self.root / candidate
        resolved = candidate.resolve(strict=False)
        if not resolved.is_relative_to(self.root):
            raise VaultPathError("Path escapes the configured Markdown vault")
        return resolved

    def _safe_note_path(self, path: Path | str, *, allow_trash: bool = False) -> Path:
        resolved = self._safe_path(path)
        if resolved.suffix.lower() != ".md":
            raise VaultPathError("Markdown note paths must end in .md")
        if not allow_trash and self._is_trash_path(resolved):
            raise VaultPathError("Use restore or purge for files inside .trash")
        return resolved

    def _is_trash_path(self, path: Path) -> bool:
        try:
            relative = path.relative_to(self.root)
        except ValueError:
            return False
        return self._is_trash_relative(relative)

    @staticmethod
    def _is_trash_relative(relative: Path) -> bool:
        return bool(relative.parts) and relative.parts[0] == _TRASH_NAME

    def _asset_directory(self, note_path: Path, note_id: int | None) -> Path:
        if note_id is None:
            return note_path.parent / _ASSETS_NAME / "unregistered"
        return note_path.parent / _ASSETS_NAME / str(note_id)

    def _remove_empty_assets_parent(self, note_path: Path, note_id: int | None) -> None:
        if note_id is None:
            return
        parent = note_path.parent / _ASSETS_NAME
        try:
            parent.rmdir()
        except OSError:
            pass

    def _move_transaction(self, moves: list[tuple[Path, Path]]) -> None:
        """Copy to staged destinations, then rename sources to rollback backups."""
        staged: list[tuple[Path, Path]] = []
        published: list[Path] = []
        backups: list[tuple[Path, Path]] = []
        transaction_id = uuid4().hex
        try:
            for source, target in moves:
                source = self._safe_path(source)
                target = self._safe_path(target)
                if not source.exists():
                    raise FileNotFoundError(source)
                target.parent.mkdir(parents=True, exist_ok=True)
                self._safe_path(target.parent)
                if target.exists():
                    raise VaultConflictError(f"Destination already exists: {target}")
                temporary = target.parent / f"{_TRANSACTION_PREFIX}{transaction_id}-{target.name}"
                staged.append((temporary, target))
                _copy_path(source, temporary)

            for temporary, target in staged:
                if target.exists():
                    raise VaultConflictError(f"Destination already exists: {target}")
                os.rename(temporary, target)
                published.append(target)

            for index, (source, _) in enumerate(moves):
                source = self._safe_path(source)
                backup = source.with_name(f"{_TRANSACTION_PREFIX}{transaction_id}-{index}")
                os.rename(source, backup)
                backups.append((backup, source))
        except Exception:
            rollback_errors: list[Exception] = []
            for backup, source in reversed(backups):
                try:
                    if backup.exists() and not source.exists():
                        os.rename(backup, source)
                except OSError as error:
                    rollback_errors.append(error)
            for target in reversed(published):
                try:
                    _remove_path(target)
                except OSError as error:
                    rollback_errors.append(error)
            for temporary, _ in staged:
                try:
                    _remove_path(temporary)
                except OSError as error:
                    rollback_errors.append(error)
            if rollback_errors:
                raise VaultError("Move failed and rollback was incomplete") from rollback_errors[0]
            raise

        for backup, _ in backups:
            try:
                _remove_path(backup)
            except OSError:
                # The move is committed at the destination. Leaving a hidden
                # transaction backup is safer than reporting a failed move.
                pass
        for temporary, _ in staged:
            _remove_path(temporary)

    def _copy_transaction(self, copies: list[tuple[Path, Path]]) -> None:
        staged: list[tuple[Path, Path]] = []
        published: list[Path] = []
        transaction_id = uuid4().hex
        try:
            for source, target in copies:
                source = self._safe_path(source)
                target = self._safe_path(target)
                if not source.exists():
                    raise FileNotFoundError(source)
                target.parent.mkdir(parents=True, exist_ok=True)
                self._safe_path(target.parent)
                if target.exists():
                    raise VaultConflictError(f"Destination already exists: {target}")
                temporary = target.parent / f"{_TRANSACTION_PREFIX}{transaction_id}-{target.name}"
                staged.append((temporary, target))
                _copy_path(source, temporary)

            for temporary, target in staged:
                if target.exists():
                    raise VaultConflictError(f"Destination already exists: {target}")
                os.rename(temporary, target)
                published.append(target)
        except Exception:
            for target in reversed(published):
                _remove_path(target)
            for temporary, _ in staged:
                _remove_path(temporary)
            raise

    @staticmethod
    def _validate_note_id(note_id: int) -> None:
        if isinstance(note_id, bool) or not isinstance(note_id, int) or note_id <= 0:
            raise ValueError("Note IDs must be positive integers")


def _read_file_parts(path: Path) -> tuple[dict[str, Any], str]:
    with path.open("r", encoding="utf-8-sig", newline="") as source:
        return _split_frontmatter(source.read())


def _read_frontmatter_id(path: Path) -> int | None:
    try:
        return _integer_or_none(_read_frontmatter(path).get("nemo_id"), "nemo_id")
    except (OSError, yaml.YAMLError, VaultFrontmatterError):
        return None


def _read_frontmatter(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8-sig", newline="") as source:
        if source.readline().rstrip("\r\n") != "---":
            return {}
        lines = []
        for line in source:
            marker = line.rstrip("\r\n")
            if marker in {"---", "..."}:
                try:
                    metadata = yaml.safe_load("".join(lines))
                except yaml.YAMLError as error:
                    raise VaultFrontmatterError("Invalid YAML frontmatter") from error
                if metadata is None:
                    return {}
                if not isinstance(metadata, dict):
                    raise VaultFrontmatterError("YAML frontmatter must be a mapping")
                return metadata
            lines.append(line)
    return {}


def _split_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].rstrip("\r\n") != "---":
        return {}, text
    for index in range(1, len(lines)):
        marker = lines[index].rstrip("\r\n")
        if marker not in {"---", "..."}:
            continue
        source = "".join(lines[1:index])
        try:
            metadata = yaml.safe_load(source)
        except yaml.YAMLError as error:
            raise VaultFrontmatterError("Invalid YAML frontmatter") from error
        if metadata is None:
            metadata = {}
        if not isinstance(metadata, dict):
            raise VaultFrontmatterError("YAML frontmatter must be a mapping")
        return metadata, "".join(lines[index + 1 :])
    return {}, text


def _join_frontmatter(metadata: Mapping[str, Any], content: str) -> str:
    try:
        serialized = yaml.safe_dump(
            dict(metadata),
            allow_unicode=True,
            sort_keys=False,
            default_flow_style=False,
            width=1000,
        ).rstrip("\n")
    except yaml.YAMLError as error:
        raise VaultFrontmatterError("Frontmatter contains unsupported YAML values") from error
    if not serialized:
        return f"---\n---\n{content}"
    return f"---\n{serialized}\n---\n{content}"


def _metadata_text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return None


def _metadata_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in {"true", "yes", "1", "on"}
    return False


def _integer_or_none(value: Any, field_name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise VaultFrontmatterError(f"Frontmatter {field_name} must be an integer")
    if isinstance(value, int):
        result = value
    elif isinstance(value, str) and value.isdecimal():
        result = int(value)
    else:
        raise VaultFrontmatterError(f"Frontmatter {field_name} must be an integer")
    if result <= 0:
        raise VaultFrontmatterError(f"Frontmatter {field_name} must be positive")
    return result


def _put_optional(metadata: dict[str, Any], key: str, value: Any) -> None:
    if value is None or value == "":
        metadata.pop(key, None)
    else:
        metadata[key] = value


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _safe_filename(title: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", title.strip()).rstrip(" .")
    if not name:
        name = "Untitled"
    if name.upper() in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}:
        name = f"_{name}"
    return name[:160].rstrip(" .") or "Untitled"


def _atomic_write_text(path: Path, text: str) -> None:
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f"{_TRANSACTION_PREFIX}{path.name}-",
        suffix=".tmp",
        dir=path.parent,
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as destination:
            destination.write(text)
            destination.flush()
            os.fsync(destination.fileno())
        os.replace(temporary, path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f"{_TRANSACTION_PREFIX}{path.name}-",
        suffix=".tmp",
        dir=path.parent,
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as destination:
            destination.write(data)
            destination.flush()
            os.fsync(destination.fileno())
        os.replace(temporary, path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def _copy_path(source: Path, destination: Path) -> None:
    if source.is_dir() and not source.is_symlink():
        shutil.copytree(source, destination, symlinks=True)
    else:
        shutil.copy2(source, destination, follow_symlinks=False)


def _remove_path(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
    elif path.exists():
        shutil.rmtree(path)
