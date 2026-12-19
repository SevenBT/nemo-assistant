"""Contracts for native Canvas tools and replayable Canvas context."""

import json

import pytest

from app.agent.contracts import ToolExecutionContext
from app.agent.request_context import validate_messages
from app.canvas.agent_tools import CanvasToolRuntime, canvas_state, model_request
from app.runtime.cancellation import CancellationToken


def _context():
    return ToolExecutionContext("canvas-doc", "trace", "call", CancellationToken())


def test_revision_markers_survive_complete_tool_history():
    elements = [{"id": "node-1", "type": "geometry", "points": [[10, 20], [50, 60]]}]
    original = canvas_state("document", "initial", elements, [])
    messages, user = model_request([], "Move it", original)

    calls = [{"id": "move", "function": {"name": "edit_canvas", "arguments": "{}"}}]
    assistant = {"role": "assistant", "content": None, "tool_calls": calls,
                 "provider_state": {"protocol": "responses", "output": []}}
    updated = canvas_state("document", "edited", elements, [])
    tool = {"role": "tool", "tool_call_id": "move",
            "content": json.dumps({"status": "success", "data": {"canvas": updated}})}
    replay, next_user = model_request([user, assistant, tool], "A little more", updated)
    validate_messages(replay)
    assert replay[1] == messages[1]
    assert replay[2] == assistant
    assert next_user["canvas_context"]["unchanged"] is True
    assert "elements" not in next_user["canvas_context"]

    replay, next_user = model_request([user, assistant], "A little more", updated)
    validate_messages(replay)
    assert next_user["canvas_context"] == updated


def test_canvas_read_pages_bind_to_the_revision():
    elements = [{"id": f"node-{index}", "type": "geometry"} for index in range(150)]
    first = canvas_state("document", "revision-1", elements, [])
    second = canvas_state("document", "revision-1", elements, [], cursor=first["next_cursor"])
    assert len(first["elements"]) + len(second["elements"]) == 150
    assert first["elements"][-1]["id"] != second["elements"][0]["id"]
    assert "next_cursor" not in second
    with pytest.raises(ValueError, match="cursor is stale"):
        canvas_state("document", "revision-2", elements, [], cursor=first["next_cursor"])


def test_canvas_tools_validate_before_crossing_to_the_ui():
    calls = []

    def dispatch(command):
        calls.append(command)
        command.finish({"status": "success", "data": {}})

    runtime = CanvasToolRuntime(dispatch, "transaction")
    invalid = runtime.execute(
        "edit_canvas",
        {"base_revision": "r", "operations": [{"type": "move", "id": "a", "x": True, "y": 3}]},
        _context(),
    )
    assert invalid["data"]["error_type"] == "param_invalid"
    assert not calls
    created = runtime.execute(
        "create_diagram",
        {"base_revision": "r", "format": "markdown", "definition": "# Main topic"},
        _context(),
    )
    assert created["status"] == "success"
    assert "Review" in created["data"]["refinement"]
    assert not runtime.refinement_requested
    tools = {tool["function"]["name"]: tool["function"] for tool in runtime.definitions()}
    assert set(tools) == {"get_canvas_state", "edit_canvas"}
    assert runtime.refinement_requested
    variants = tools["edit_canvas"]["parameters"]["properties"]["operations"]["items"]["anyOf"]
    assert {variant["properties"]["type"]["enum"][0] for variant in variants} == {"move", "resize", "set_style"}
    rejected = runtime.execute(
        "edit_canvas",
        {"base_revision": "r2", "operations": [{"type": "delete", "id": "a"}]},
        _context(),
    )
    assert rejected["data"]["error_type"] == "param_invalid"
    adjusted = runtime.execute(
        "edit_canvas",
        {"base_revision": "r2", "operations": [{"type": "move", "id": "a", "x": 2, "y": 3}]},
        _context(),
    )
    assert adjusted["status"] == "success"
    assert runtime.refinement_applied
    assert not runtime.definitions()
    assert len(calls) == 2
    assert all(call.transaction_id == "transaction" for call in calls)
    duplicate = runtime.execute(
        "edit_canvas",
        {"base_revision": "r3", "operations": [{"type": "move", "id": "a", "x": 4, "y": 3}]},
        _context(),
    )
    assert duplicate["data"]["error_type"] == "param_invalid"
    assert len(calls) == 2


def test_layout_refinement_does_not_expose_graph_mutations():
    runtime = CanvasToolRuntime(lambda _command: pytest.fail("unexpected dispatch"), "layout", layout_only=True)
    assert [tool["function"]["name"] for tool in runtime.definitions()] == ["get_canvas_state", "edit_canvas"]
    rejected = runtime.execute(
        "edit_canvas",
        {"base_revision": "r", "operations": [{"type": "delete", "id": "node-1"}]},
        _context(),
    )
    assert rejected["data"]["error_type"] == "param_invalid"
