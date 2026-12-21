"""Plan safe link rewrites when a Markdown note changes vault path."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit, urlunsplit


_WIKI_LINK = re.compile(r"\[\[([^\]|#]+)(?:#([^\]|]+))?(?:\|([^\]]+))?\]\]")
_MARKDOWN_LINK = re.compile(
    r"\]\(\s*(?:<(?P<angle>[^<>]+)>|(?P<bare>[^)\s]+))"
    r"(?P<tail>(?:\s+[\"'][^)]*[\"'])?\s*\))"
)
_MARKDOWN_REFERENCE = re.compile(
    r"(?m)^ {0,3}\[[^\]\n]+\]:[ \t]*(?:<(?P<angle>[^<>\n]+)>|(?P<bare>[^\s\n]+))"
)
_FENCE = re.compile(r"^ {0,3}(?P<marker>`{3,}|~{3,})")


def _file_version(stat: os.stat_result) -> tuple[int, int, int, int]:
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


@dataclass
class LinkUpdatePlan:
    """Text updates keyed by each note's path before the move."""

    updates: dict[Path, str] = field(default_factory=dict)
    ambiguous_references: list[tuple[Path, str]] = field(default_factory=list)
    failed_references: list[Path] = field(default_factory=list)
    source_path: Path | None = None
    destination_path: Path | None = None
    file_versions: dict[Path, tuple[int, int, int, int]] = field(default_factory=dict)

    def file_is_current(self, path: Path) -> bool:
        expected = self.file_versions.get(path)
        if expected is None:
            return True
        try:
            return expected == _file_version(path.stat())
        except FileNotFoundError:
            return False


def plan_note_link_updates(
    vault_root: Path,
    note_paths: list[Path],
    source: Path,
    destination: Path,
    source_content_override: str | None = None,
) -> LinkUpdatePlan:
    """Find links that uniquely identify ``source`` and point them at ``destination``.

    Wiki links are resolved from the vault root. Markdown destinations are
    resolved relative to the referencing note. Links in code are ignored.
    """
    root = vault_root.expanduser().resolve()
    source_path = source.expanduser().resolve()
    destination_path = destination.expanduser().resolve()
    plan = LinkUpdatePlan(source_path=source_path, destination_path=destination_path)
    if source_path == destination_path:
        return plan
    _require_inside_vault(root, source_path)
    _require_inside_vault(root, destination_path)

    paths = sorted(
        {path.expanduser().resolve() for path in note_paths},
        key=lambda path: str(path).casefold(),
    )
    if source_path not in paths:
        paths.append(source_path)
    for note_path in paths:
        version = None
        try:
            if note_path == source_path and source_content_override is not None:
                content = source_content_override
            else:
                with note_path.open(encoding="utf-8") as stream:
                    version = _file_version(os.fstat(stream.fileno()))
                    content = _body_text(stream.read())
        except (OSError, UnicodeError):
            continue

        visible_content = _mask_code(content)
        updated = content
        replacements: list[tuple[int, int, str]] = []
        has_ambiguous_reference = False

        for match in _WIKI_LINK.finditer(visible_content):
            target = match.group(1).strip()
            matches = _resolve_wiki_target(root, paths, target)
            if len(matches) > 1 and source_path in matches:
                plan.ambiguous_references.append((note_path, target))
                has_ambiguous_reference = True
                continue
            if matches != [source_path]:
                continue

            new_target = _wiki_target(root, destination_path, target)
            heading = match.group(2)
            alias = match.group(3)
            replacement = f"[[{new_target}"
            if heading is not None:
                replacement += f"#{heading}"
            if alias is not None:
                replacement += f"|{alias}"
            replacement += "]]"
            replacements.append((match.start(), match.end(), replacement))

        reference_path_after_move = destination_path if note_path == source_path else note_path
        for match in _MARKDOWN_LINK.finditer(visible_content):
            destination_group = "angle" if match.group("angle") is not None else "bare"
            target_text = match.group(destination_group)
            resolved = _resolve_relative_target(root, note_path, target_text)
            if resolved != source_path:
                continue

            new_target = _relative_markdown_target(
                root,
                reference_path_after_move,
                destination_path,
                target_text,
                destination_group == "bare",
            )
            start, end = match.span(destination_group)
            replacements.append((start, end, new_target))

        for match in _MARKDOWN_REFERENCE.finditer(visible_content):
            destination_group = "angle" if match.group("angle") is not None else "bare"
            target_text = match.group(destination_group)
            resolved = _resolve_relative_target(root, note_path, target_text)
            if resolved != source_path:
                continue
            new_target = _relative_markdown_target(
                root,
                reference_path_after_move,
                destination_path,
                target_text,
                destination_group == "bare",
            )
            start, end = match.span(destination_group)
            replacements.append((start, end, new_target))

        for start, end, replacement in sorted(replacements, reverse=True):
            updated = updated[:start] + replacement + updated[end:]
        if updated != content:
            plan.updates[note_path] = updated
        if version is not None and (note_path == source_path or updated != content or has_ambiguous_reference):
            plan.file_versions[note_path] = version

    plan.ambiguous_references = list(dict.fromkeys(plan.ambiguous_references))
    return plan


def _body_text(content: str) -> str:
    """Return Markdown body text without a leading YAML frontmatter block."""
    if content.startswith("\ufeff"):
        content = content[1:]
    if not content.startswith("---\n") and not content.startswith("---\r\n"):
        return content
    match = re.match(r"\A---\r?\n.*?\r?\n---(?:\r?\n|\Z)", content, re.DOTALL)
    return content[match.end():] if match else content


def _require_inside_vault(root: Path, path: Path) -> None:
    try:
        path.relative_to(root)
    except ValueError as error:
        raise ValueError("Note paths must stay inside the Markdown vault") from error


def _resolve_wiki_target(root: Path, note_paths: list[Path], target: str) -> list[Path]:
    normalized = target.replace("\\", "/").strip()
    if not normalized or normalized.startswith("/") or re.match(r"^[a-zA-Z]:/", normalized):
        return []

    if "/" in normalized:
        candidate = root / normalized
        if not normalized.casefold().endswith(".md"):
            candidate = Path(f"{candidate}.md")
        try:
            resolved = candidate.resolve()
            _require_inside_vault(root, resolved)
        except (OSError, ValueError):
            return []
        return [path for path in note_paths if path == resolved]

    stem = Path(normalized).stem
    return [path for path in note_paths if path.stem.casefold() == stem.casefold()]


def _wiki_target(root: Path, destination: Path, original_target: str) -> str:
    relative = destination.relative_to(root).as_posix()
    if not original_target.casefold().endswith(".md"):
        return relative[:-3] if relative.casefold().endswith(".md") else relative
    return relative


def _resolve_relative_target(root: Path, note_path: Path, destination: str) -> Path | None:
    parsed = urlsplit(destination)
    if parsed.scheme or parsed.netloc or parsed.path.startswith(("/", "\\")):
        return None
    path_text = unquote(parsed.path)
    if not path_text:
        return None
    try:
        target_path = (note_path.parent / path_text).resolve()
        if not target_path.is_file() and not Path(path_text).suffix:
            target_path = target_path.with_suffix(".md")
        _require_inside_vault(root, target_path)
    except (OSError, ValueError):
        return None
    return target_path


def _relative_markdown_target(
    root: Path,
    reference_path: Path,
    destination: Path,
    original_target: str,
    encode_path: bool,
) -> str:
    parsed = urlsplit(original_target)
    relative = Path(os.path.relpath(destination, start=reference_path.parent)).as_posix()
    if not parsed.path.casefold().endswith(".md") and relative.casefold().endswith(".md"):
        relative = relative[:-3]
    if encode_path:
        relative = quote(relative, safe="/-._~")
    return urlunsplit(("", "", relative, parsed.query, parsed.fragment))


def _mask_code(content: str) -> str:
    """Return same-length text with fenced and inline code replaced by spaces."""
    characters = list(content)
    lines = content.splitlines(keepends=True)
    offset = 0
    fence_marker = ""

    for line in lines:
        fence = _FENCE.match(line)
        if fence_marker:
            _blank_range(characters, offset, offset + len(line))
            marker = fence.group("marker") if fence else ""
            if marker and marker[0] == fence_marker[0] and len(marker) >= len(fence_marker):
                fence_marker = ""
            offset += len(line)
            continue
        if fence:
            fence_marker = fence.group("marker")
            _blank_range(characters, offset, offset + len(line))
            offset += len(line)
            continue

        _mask_inline_code(characters, line, offset)
        offset += len(line)

    return "".join(characters)


def _mask_inline_code(characters: list[str], line: str, offset: int) -> None:
    index = 0
    while index < len(line):
        if line[index] != "`":
            index += 1
            continue
        run_end = index + 1
        while run_end < len(line) and line[run_end] == "`":
            run_end += 1
        marker = line[index:run_end]
        closing = line.find(marker, run_end)
        if closing < 0:
            index = run_end
            continue
        closing_end = closing + len(marker)
        _blank_range(characters, offset + index, offset + closing_end)
        index = closing_end


def _blank_range(characters: list[str], start: int, end: int) -> None:
    for index in range(start, end):
        if characters[index] not in "\r\n":
            characters[index] = " "
