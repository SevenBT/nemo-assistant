"""Geometry helpers for selecting OCR text directly from a screenshot."""
from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from math import isfinite

from PyQt6.QtCore import QPointF, QRectF

# OCR splits visual rows into boxes. These ratios restore rows and spacing.
_ROW_OVERLAP_RATIO = 0.5
_WORD_GAP_RATIO = 0.4
_INDENT_GAP_RATIO = 0.9


@dataclass(frozen=True)
class SelectableTextBox:
    text: str
    source_box: tuple[tuple[float, float], ...]
    bounds: QRectF
    boundaries: tuple[float, ...]


def normalize_ocr_entries(result) -> list[list]:
    """Convert RapidOCR results to plain Python values safe for Qt signals."""
    entries = []
    for entry in result if result is not None else []:
        try:
            if len(entry) < 2 or not entry[1]:
                continue
            box = tuple((float(point[0]), float(point[1])) for point in entry[0])
        except (TypeError, ValueError, IndexError):
            continue
        if len(box) != 4 or not all(isfinite(value) for point in box for value in point):
            continue
        entries.append([box, str(entry[1])])
    return entries


def map_ocr_boxes(
    entries: list[list], image_width: int, image_height: int, target: QRectF,
) -> list[SelectableTextBox]:
    """Map OCR image pixels to the screenshot overlay's logical coordinates."""
    if image_width <= 0 or image_height <= 0 or not target.isValid():
        return []

    rows = _group_rows(entries)
    scale_x = target.width() / image_width
    scale_y = target.height() / image_height
    mapped = []
    for row in rows:
        for item in sorted(row, key=lambda value: value["metrics"]["left"]):
            source_box = tuple(item["entry"][0])
            xs = [point[0] for point in source_box]
            ys = [point[1] for point in source_box]
            left = target.left() + min(xs) * scale_x
            right = target.left() + max(xs) * scale_x
            top = target.top() + min(ys) * scale_y
            bottom = target.top() + max(ys) * scale_y
            bounds = QRectF(left, top, right - left, bottom - top).intersected(target)
            if not bounds.isValid():
                continue
            content = item["entry"][1]
            mapped.append(SelectableTextBox(
                text=content,
                source_box=source_box,
                bounds=bounds,
                boundaries=_character_position_fractions(content),
            ))
    return mapped


def select_text_between(
    boxes: list[SelectableTextBox], anchor: QPointF, focus: QPointF,
) -> tuple[str, dict[int, tuple[int, int]]] | None:
    """Resolve a drag gesture to text ranges, preserving OCR line layout."""
    start = _cursor_at(boxes, anchor, near_only=True)
    end = _cursor_at(boxes, focus)
    if start is None or end is None:
        return None
    if (start[0], start[1]) > (end[0], end[1]):
        start, end = end, start

    fragments = []
    ranges = {}
    for index in range(start[0], end[0] + 1):
        box = boxes[index]
        first = start[1] if index == start[0] else 0
        last = end[1] if index == end[0] else len(box.text)
        fragment = box.text[first:last]
        if not fragment:
            continue
        ranges[index] = (first, last)
        fragments.append([box.source_box, fragment])

    text = reconstruct_ocr_layout(fragments)
    return (text, ranges) if text else None


def reconstruct_ocr_layout(result) -> str:
    """Rebuild text rows and spacing from OCR box geometry."""
    rows = _group_rows(result)
    items = [item for row in rows for item in row]
    if not items:
        return ""

    block_left = min(item["metrics"]["left"] for item in items)
    glyph_width = _estimate_glyph_width(items)
    return "\n".join(
        _assemble_row(
            sorted(row, key=lambda item: item["metrics"]["left"]),
            block_left,
            glyph_width,
        )
        for row in rows
    )


def _cursor_at(
    boxes: list[SelectableTextBox], point: QPointF, *, near_only: bool = False,
) -> tuple[int, int] | None:
    nearest = None
    nearest_distance = (float("inf"), float("inf"))
    for index, box in enumerate(boxes):
        bounds = box.bounds
        dx = max(bounds.left() - point.x(), 0.0, point.x() - bounds.right())
        dy = max(bounds.top() - point.y(), 0.0, point.y() - bounds.bottom())
        if near_only and (dx > 12 or dy > 12):
            continue
        # Follow the closest row even when the drag ends in its right margin.
        distance = (dy, dx)
        if distance < nearest_distance:
            nearest = index
            nearest_distance = distance

    if nearest is None:
        return None
    box = boxes[nearest]
    fraction = (point.x() - box.bounds.left()) / box.bounds.width()
    index = min(
        range(len(box.boundaries)),
        key=lambda index: abs(box.boundaries[index] - fraction),
    )
    return nearest, index


def _character_position_fractions(text: str) -> tuple[float, ...]:
    """Estimate boundaries because RapidOCR supplies one polygon per text run."""
    if not text:
        return (0.0,)
    weights = [_character_weight(char) for char in text]
    total = sum(weights)
    if total <= 0:
        weights = [1.0] * len(text)
        total = float(len(text))

    boundaries = [0.0]
    consumed = 0.0
    for index, weight in enumerate(weights, start=1):
        consumed += weight
        equal_width = index / len(text)
        estimated_width = consumed / total
        boundaries.append((equal_width + estimated_width) / 2.0)
    return tuple(boundaries)


def _character_weight(char: str) -> float:
    if unicodedata.combining(char):
        return 0.0
    if unicodedata.east_asian_width(char) in ("F", "W"):
        return 1.0
    if char.isspace() or char in "ilI|!.,:;'`":
        return 0.32
    if char in "MW@%&":
        return 0.9
    if char.isupper():
        return 0.67
    if char.isdigit():
        return 0.56
    return 0.54


def _group_rows(result) -> list[list[dict]]:
    items = []
    for entry in result if result is not None else []:
        try:
            if len(entry) < 2 or not entry[1]:
                continue
            metrics = _box_metrics(entry[0])
        except (TypeError, ValueError, IndexError):
            continue
        items.append({"entry": entry, "metrics": metrics})

    items.sort(key=lambda item: item["metrics"]["cy"])
    rows: list[list[dict]] = []
    for item in items:
        placed = False
        for row in rows:
            metrics = [value["metrics"] for value in row]
            avg_cy = sum(value["cy"] for value in metrics) / len(metrics)
            avg_height = sum(value["height"] for value in metrics) / len(metrics)
            if abs(item["metrics"]["cy"] - avg_cy) <= avg_height * _ROW_OVERLAP_RATIO:
                row.append(item)
                placed = True
                break
        if not placed:
            rows.append([item])
    return rows


def _box_metrics(box) -> dict[str, float]:
    xs = [float(point[0]) for point in box]
    ys = [float(point[1]) for point in box]
    left, right = min(xs), max(xs)
    top, bottom = min(ys), max(ys)
    return {
        "left": left,
        "right": right,
        "cy": (top + bottom) / 2.0,
        "height": max(bottom - top, 1.0),
    }


def _estimate_glyph_width(items: list[dict]) -> float:
    widths = []
    for item in items:
        metrics = item["metrics"]
        count = max(len(item["entry"][1]), 1)
        width = (metrics["right"] - metrics["left"]) / count
        if width > 0:
            widths.append(width)
    return sum(widths) / len(widths) if widths else 1.0


def _assemble_row(row: list[dict], block_left: float, glyph_width: float) -> str:
    parts = []
    first_metrics = row[0]["metrics"]
    indent = round(
        (first_metrics["left"] - block_left) / (glyph_width * _INDENT_GAP_RATIO)
    )
    if indent > 0:
        parts.append(" " * indent)

    previous_right = None
    for item in row:
        metrics = item["metrics"]
        if previous_right is not None:
            gap = metrics["left"] - previous_right
            if gap > metrics["height"] * _WORD_GAP_RATIO:
                spaces = max(1, round(gap / (glyph_width * _INDENT_GAP_RATIO)))
                parts.append(" " * spaces)
        parts.append(item["entry"][1])
        previous_right = metrics["right"]
    return "".join(parts)
