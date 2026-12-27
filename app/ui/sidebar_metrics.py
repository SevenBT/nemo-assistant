"""Shared width rules for the left-hand list sidebars."""

from __future__ import annotations


# Common desktop sidebar bounds: narrow enough for compact windows, but still
# wide enough to keep search controls and list rows usable.
LIST_SIDEBAR_MIN_WIDTH = 270
LIST_SIDEBAR_MAX_WIDTH = 600
LIST_SIDEBAR_DEFAULT_WIDTH = 360
LIST_SIDEBAR_COLLAPSE_SLACK = 48
LIST_SIDEBAR_COLLAPSE_WIDTH = LIST_SIDEBAR_MIN_WIDTH - LIST_SIDEBAR_COLLAPSE_SLACK


def normalize_sidebar_width(
    width: object, *, default: int = LIST_SIDEBAR_DEFAULT_WIDTH,
) -> int:
    """Clamp a persisted or restored sidebar width to the supported range."""
    try:
        value = int(width)
    except (TypeError, ValueError):
        value = default
    if value <= 0:
        value = default
    return max(LIST_SIDEBAR_MIN_WIDTH, min(value, LIST_SIDEBAR_MAX_WIDTH))
