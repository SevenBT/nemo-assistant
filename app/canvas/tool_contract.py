"""Versioned schemas shared by the Canvas agent and Drawnix adapter build."""

from __future__ import annotations

from typing import Any


CANVAS_CONTRACT_VERSION = 1

MAX_DEFINITION = 10_000
MAX_OPERATIONS = 100
MAX_SEARCH_RESULTS = 20
MAX_CANVAS_ID_LENGTH = 120
MAX_CANVAS_TEXT_LENGTH = 2_000
MAX_CANVAS_COORDINATE = 100_000
MIN_CANVAS_DIMENSION = 20
MAX_CANVAS_DIMENSION = 2_000
MAX_CANVAS_STROKE_WIDTH = 20
MAX_CANVAS_LIBRARY_LABEL = 240
MAX_CANVAS_LIBRARY_GROUPS = 20
MAX_CANVAS_LIBRARY_NODES = 100
MAX_CANVAS_LIBRARY_EDGES = 200
MAX_GENERATED_ELEMENTS = 500
MAX_LAYOUT_ELEMENTS = 2_000

SHAPES = (
    "rectangle", "ellipse", "diamond", "parallelogram", "terminal", "database", "document",
    "roundRectangle", "triangle", "hexagon", "octagon", "trapezoid", "process",
    "decision", "data", "connector",
)

ARROW_MARKERS = (
    "none", "arrow", "open-triangle", "solid-triangle", "sharp-arrow",
    "one-side-up", "one-side-down", "hollow-triangle", "single-slash",
)

LINE_STYLES = ("solid", "dashed", "dotted")
EDGE_SHAPES = ("straight", "curve", "elbow")
LAYOUT_DIRECTIONS = ("RIGHT", "DOWN", "LEFT", "UP")


def _string(maximum: int, minimum: int = 1, *, pattern: str | None = None) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "string", "minLength": minimum, "maxLength": maximum}
    if pattern is not None:
        schema["pattern"] = pattern
    return schema


def _number(minimum: float, maximum: float) -> dict[str, Any]:
    return {"type": "number", "minimum": minimum, "maximum": maximum}


def _integer(minimum: int, maximum: int) -> dict[str, Any]:
    return {"type": "integer", "minimum": minimum, "maximum": maximum}


def _choice(*values: str) -> dict[str, Any]:
    return {"type": "string", "enum": list(values)}


def _object(
    fields: dict[str, Any],
    required: list[str] | tuple[str, ...] = (),
    *,
    min_properties: int | None = None,
    dependent_required: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": fields,
        "required": list(required),
        "additionalProperties": False,
    }
    if min_properties is not None:
        schema["minProperties"] = min_properties
    if dependent_required:
        schema["dependentRequired"] = dependent_required
    return schema


def _operation(
    name: str,
    fields: dict[str, Any],
    required: list[str] | tuple[str, ...] = (),
    *,
    min_properties: int | None = None,
    dependent_required: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    return _object(
        {"type": _choice(name), **fields},
        ["type", *required],
        min_properties=min_properties,
        dependent_required=dependent_required,
    )


_ID = _string(MAX_CANVAS_ID_LENGTH)
_COORDINATE = _number(-MAX_CANVAS_COORDINATE, MAX_CANVAS_COORDINATE)
_DIMENSION = _number(MIN_CANVAS_DIMENSION, MAX_CANVAS_DIMENSION)
_TEXT = _string(MAX_CANVAS_TEXT_LENGTH)
_LIBRARY_LABEL = _string(MAX_CANVAS_LIBRARY_LABEL)
_OPTIONAL_LIBRARY_LABEL = _string(MAX_CANVAS_LIBRARY_LABEL, minimum=0)
_COLOR = _string(7, pattern=r"\#[0-9a-fA-F]{6}")
_POSITION = {"x": _COORDINATE, "y": _COORDINATE}
_DIMENSIONS = {"width": _DIMENSION, "height": _DIMENSION}
_EDGE_STYLE = {
    "text": _string(MAX_CANVAS_TEXT_LENGTH, minimum=0),
    "arrow": _choice(*ARROW_MARKERS),
    "stroke": _COLOR,
    "stroke_width": _number(0.1, MAX_CANVAS_STROKE_WIDTH),
    "line_style": _choice(*LINE_STYLES),
    "shape": _choice(*EDGE_SHAPES),
}


EDIT_OPERATIONS: dict[str, dict[str, Any]] = {
    "move": _operation("move", {"id": _ID, **_POSITION}, ["id", "x", "y"]),
    "resize": _operation("resize", {"id": _ID, **_DIMENSIONS}, ["id", "width", "height"]),
    "add_text": _operation("add_text", {"text": _TEXT, **_POSITION}, ["text"]),
    "add_shape": _operation(
        "add_shape", {"shape": _choice(*SHAPES), "text": _TEXT, **_POSITION, **_DIMENSIONS},
        ["shape", "x", "y", "width", "height"],
    ),
    "update_text": _operation("update_text", {"id": _ID, "text": _TEXT}, ["id", "text"]),
    "set_style": _operation(
        "set_style",
        {
            "id": _ID,
            "fill": _COLOR,
            "stroke": _COLOR,
            "opacity": _number(0, 1),
            "stroke_width": _number(0.1, MAX_CANVAS_STROKE_WIDTH),
        },
        ["id"],
        min_properties=3,
    ),
    "delete": _operation("delete", {"id": _ID}, ["id"]),
    "add_mind_child": _operation("add_mind_child", {"parent_id": _ID, "text": _TEXT}, ["parent_id", "text"]),
    "add_edge": _operation(
        "add_edge", {"source_id": _ID, "target_id": _ID, **_EDGE_STYLE}, ["source_id", "target_id"],
    ),
    "update_edge": _operation(
        "update_edge", {"id": _ID, "source_id": _ID, "target_id": _ID, **_EDGE_STYLE},
        ["id"], min_properties=3,
    ),
    "delete_edge": _operation("delete_edge", {"id": _ID}, ["id"]),
    "insert_symbol": _operation(
        "insert_symbol",
        {"symbol_id": _ID, "text": _LIBRARY_LABEL, **_POSITION},
        ["symbol_id"],
        dependent_required={"x": ["y"], "y": ["x"]},
    ),
    "replace_symbol": _operation("replace_symbol", {"id": _ID, "symbol_id": _ID}, ["id", "symbol_id"]),
    "insert_template": _operation(
        "insert_template",
        {"template_id": _ID, **_POSITION},
        ["template_id"],
        dependent_required={"x": ["y"], "y": ["x"]},
    ),
}

_READ_SCHEMA = _object({
    "ids": {"type": "array", "items": _ID, "minItems": 1, "maxItems": 25},
    "cursor": _string(150),
})

_SEARCH_SCHEMA = _object({
    "query": _string(240, minimum=0),
    "kind": _choice("symbol", "template"),
    "category": _ID,
    "limit": _integer(1, MAX_SEARCH_RESULTS),
})

LIBRARY_DIAGRAM_SCHEMA = _object({
    "category": _ID,
    "direction": _choice("RIGHT", "DOWN"),
    "groups": {
        "type": "array", "minItems": 0, "maxItems": MAX_CANVAS_LIBRARY_GROUPS,
        "items": _object({"id": _ID, "label": _LIBRARY_LABEL, "parent": _ID}, ["id", "label"]),
    },
    "nodes": {
        "type": "array", "minItems": 1, "maxItems": MAX_CANVAS_LIBRARY_NODES,
        "items": _object(
            {"id": _ID, "label": _LIBRARY_LABEL, "symbol_id": _ID, "group": _ID},
            ["id", "label", "symbol_id"],
        ),
    },
    "edges": {
        "type": "array", "minItems": 0, "maxItems": MAX_CANVAS_LIBRARY_EDGES,
        "items": _object(
            {"source": _ID, "target": _ID, "label": _OPTIONAL_LIBRARY_LABEL}, ["source", "target"],
        ),
    },
}, ["category", "nodes", "edges"])

_CREATE_SCHEMA = {
    "type": "object",
    "anyOf": [
        _object({
            "base_revision": _ID,
            "format": _choice("library"),
            "diagram": LIBRARY_DIAGRAM_SCHEMA,
            "mode": _choice("append", "replace"),
        }, ["base_revision", "format", "diagram"]),
        _object({
            "base_revision": _ID,
            "format": _choice("markdown", "mermaid"),
            "definition": _string(MAX_DEFINITION),
        }, ["base_revision", "format", "definition"]),
    ],
}


def edit_tool_schema(operation_names: list[str] | tuple[str, ...] | None = None) -> dict[str, Any]:
    names = tuple(operation_names) if operation_names is not None else tuple(EDIT_OPERATIONS)
    variants = [EDIT_OPERATIONS[name] for name in names]
    return _object({
        "base_revision": _ID,
        "operations": {"type": "array", "items": {"anyOf": variants}, "minItems": 1, "maxItems": MAX_OPERATIONS},
    }, ["base_revision", "operations"])


EDITOR_OPERATIONS: dict[str, dict[str, Any]] = {
    "create_mindmap": _operation(
        "create_mindmap", {"markdown": _string(MAX_DEFINITION)}, ["markdown"],
    ),
    "create_flowchart": _operation(
        "create_flowchart", {"mermaid": _string(MAX_DEFINITION)}, ["mermaid"],
    ),
    "create_library_diagram": _operation(
        "create_library_diagram",
        {"diagram": LIBRARY_DIAGRAM_SCHEMA, "mode": _choice("append", "replace")},
        ["diagram"],
    ),
    **EDIT_OPERATIONS,
    "reconnect": _operation(
        "reconnect", {"id": _ID, "source_id": _ID, "target_id": _ID, **_EDGE_STYLE},
        ["id"], min_properties=3,
    ),
    "layout": _operation("layout", {"direction": _choice(*LAYOUT_DIRECTIONS)}),
}

CANVAS_TOOL_SCHEMAS = {
    "get_canvas_state": _READ_SCHEMA,
    "search_canvas_library": _SEARCH_SCHEMA,
    "create_diagram": _CREATE_SCHEMA,
}

CANVAS_CONTRACT: dict[str, Any] = {
    "version": CANVAS_CONTRACT_VERSION,
    "limits": {
        "maxDefinition": MAX_DEFINITION,
        "maxOperations": MAX_OPERATIONS,
        "maxSearchResults": MAX_SEARCH_RESULTS,
        "maxIdLength": MAX_CANVAS_ID_LENGTH,
        "maxTextLength": MAX_CANVAS_TEXT_LENGTH,
        "maxCoordinate": MAX_CANVAS_COORDINATE,
        "minDimension": MIN_CANVAS_DIMENSION,
        "maxDimension": MAX_CANVAS_DIMENSION,
        "maxStrokeWidth": MAX_CANVAS_STROKE_WIDTH,
        "maxLibraryLabel": MAX_CANVAS_LIBRARY_LABEL,
        "maxLibraryGroups": MAX_CANVAS_LIBRARY_GROUPS,
        "maxLibraryNodes": MAX_CANVAS_LIBRARY_NODES,
        "maxLibraryEdges": MAX_CANVAS_LIBRARY_EDGES,
        "maxGeneratedElements": MAX_GENERATED_ELEMENTS,
        "maxLayoutElements": MAX_LAYOUT_ELEMENTS,
    },
    "tools": {
        **CANVAS_TOOL_SCHEMAS,
        "edit_canvas": edit_tool_schema(),
    },
    "editorOperations": {"anyOf": list(EDITOR_OPERATIONS.values())},
}
