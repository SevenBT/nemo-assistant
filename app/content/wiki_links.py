"""Markdown wiki-link parsing and note-path resolution."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path


_WIKI_LINK_RE = re.compile(
    r"\[\[([^\]|#]+)(?:#([^\]|]+))?(?:\|([^\]]+))?\]\]"
)
_FENCE_RE = re.compile(r"^ {0,3}(\x60{3,}|~{3,})")
_HEADING_RE = re.compile(r"^ {0,3}(#{1,6})\s+(.+)")
_TRAILING_HEADING_MARKS_RE = re.compile(r"\s+#+\s*$")


@dataclass
class WikiLink:
    """A wiki link and its character range in the source text."""

    target: str
    heading: str | None
    alias: str | None
    start: int
    end: int


def parse_wiki_links(text: str) -> list[WikiLink]:
    """Return every wiki-link token in *text*."""

    links: list[WikiLink] = []
    for match in _WIKI_LINK_RE.finditer(text):
        links.append(
            WikiLink(
                target=match.group(1).strip(),
                heading=match.group(2).strip() if match.group(2) else None,
                alias=match.group(3).strip() if match.group(3) else None,
                start=match.start(),
                end=match.end(),
            )
        )
    return links


def extract_headings(text: str) -> list[tuple[int, str]]:
    """Return Markdown headings outside fenced code blocks."""

    headings: list[tuple[int, str]] = []
    fence_character: str | None = None
    fence_length = 0

    for line in text.splitlines():
        fence_match = _FENCE_RE.match(line)
        if fence_character is not None:
            marker = fence_match.group(1) if fence_match else ""
            if marker and marker[0] == fence_character and len(marker) >= fence_length:
                fence_character = None
                fence_length = 0
            continue

        if fence_match:
            marker = fence_match.group(1)
            fence_character = marker[0]
            fence_length = len(marker)
            continue

        heading_match = _HEADING_RE.match(line)
        if heading_match:
            title = _TRAILING_HEADING_MARKS_RE.sub("", heading_match.group(2)).strip()
            headings.append((len(heading_match.group(1)), title))

    return headings


def resolve_link(target: str, notes_dir: Path) -> Path | None:
    """Resolve a wiki-link target below *notes_dir*."""

    if "/" in target:
        direct_path = notes_dir / f"{target}.md"
        if direct_path.exists():
            return direct_path

        direct_path = notes_dir / target
        if direct_path.exists() and direct_path.is_file():
            return direct_path

    for candidate in (notes_dir / f"{target}.md", notes_dir / target):
        if candidate.exists():
            return candidate

    wanted = target.lower()
    for markdown_path in notes_dir.rglob("*.md"):
        if markdown_path.stem.lower() == wanted:
            return markdown_path

    return None
