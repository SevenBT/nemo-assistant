"""Contracts for native Canvas tools and replayable Canvas context."""

import json

import pytest

from app.agent.contracts import ToolExecutionContext
from app.agent.request_context import validate_messages
from app.canvas.agent_tools import CanvasToolRuntime, canvas_state, model_request
from app.canvas.tool_contract import CANVAS_CONTRACT, CANVAS_CONTRACT_VERSION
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


def test_model_history_omits_a_cancelled_canvas_turn():
    cancelled_turn = {
        "role": "user",
        "content": "Add many more workflow steps",
        "canvas_context": canvas_state("document", "revision-1", [], []),
        "canvas_cancelled": True,
    }
    partial_tool_call = {
        "role": "assistant",
        "content": None,
        "tool_calls": [{"id": "unfinished", "function": {"name": "create_diagram", "arguments": "{}"}}],
    }
    current = canvas_state(
        "document", "revision-2", [{"id": "current-node", "type": "geometry"}], [],
    )

    messages, next_user = model_request([cancelled_turn, partial_tool_call], "Rename the current node", current)

    assert len(messages) == 2
    assert messages[-1]["role"] == "user"
    assert "Add many more workflow steps" not in messages[-1]["content"]
    assert next_user["canvas_context"] == current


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


def test_canvas_tool_definitions_use_the_shared_versioned_contract():
    runtime = CanvasToolRuntime(lambda _command: None, "contract")
    tools = {
        tool["function"]["name"]: tool["function"]["parameters"]
        for tool in runtime.definitions()
    }

    assert CANVAS_CONTRACT_VERSION == CANVAS_CONTRACT["version"]
    assert tools == CANVAS_CONTRACT["tools"]


def test_create_diagram_schema_requires_fields_for_each_format():
    runtime = CanvasToolRuntime(lambda _command: pytest.fail("invalid tool input reached the UI"), "contract")
    invalid_requests = [
        {"base_revision": "r", "format": "markdown"},
        {"base_revision": "r", "format": "library"},
        {"base_revision": "r", "format": "markdown", "definition": "# Main", "mode": "replace"},
    ]

    for arguments in invalid_requests:
        result = runtime.execute("create_diagram", arguments, _context())
        assert result["data"]["error_type"] == "param_invalid"
    missing_definition = runtime.execute("create_diagram", invalid_requests[0], _context())
    assert "definition" in missing_definition["data"]["message"]


def test_layout_refinement_does_not_expose_graph_mutations():
    runtime = CanvasToolRuntime(lambda _command: pytest.fail("unexpected dispatch"), "layout", layout_only=True)
    tools = {tool["function"]["name"]: tool["function"] for tool in runtime.definitions()}
    assert list(tools) == ["get_canvas_state", "edit_canvas"]
    allowed_operations = tools["edit_canvas"]["parameters"]["properties"]["operations"]["items"]["anyOf"]
    assert {item["properties"]["type"]["enum"][0] for item in allowed_operations} == {
        "move", "resize", "set_style",
    }
    rejected = runtime.execute(
        "edit_canvas",
        {"base_revision": "r", "operations": [{"type": "delete", "id": "node-1"}]},
        _context(),
    )
    assert rejected["data"]["error_type"] == "param_invalid"


def test_shared_contract_rejects_partial_position_and_empty_updates():
    runtime = CanvasToolRuntime(lambda _command: pytest.fail("invalid contract input reached the UI"), "contract")
    invalid_operations = [
        {"type": "insert_symbol", "symbol_id": "database", "x": 10},
        {"type": "set_style", "id": "node-1"},
        {"type": "update_edge", "id": "edge-1"},
    ]

    for operation in invalid_operations:
        result = runtime.execute(
            "edit_canvas", {"base_revision": "revision", "operations": [operation]}, _context()
        )
        assert result["data"]["error_type"] == "param_invalid"


@pytest.fixture
def catalog_path(tmp_path):
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps({
        "version": 1,
        "categories": [
            {"id": "architecture", "zh": "软件架构", "en": "Architecture"},
            {"id": "data", "zh": "数据", "en": "Data"},
        ],
        "symbols": [
            {"id": "database-backup", "zh": "备份", "en": "Database backup",
             "aliases": ["storage"], "categories": ["architecture"], "asset": "backup.json"},
            {"id": "database", "zh": "数据库", "en": "Database",
             "aliases": ["SQL"], "categories": ["architecture", "data"], "asset": "db.json"},
        ],
        "templates": [
            {"id": "database-replica", "zh": "数据库复制", "en": "Database replica",
             "aliases": [], "categories": ["data"], "diagram": {"nodes": []}},
        ],
    }), encoding="utf-8")
    return path


def test_canvas_catalog_search_reads_bundled_metadata_without_gui_dispatch(catalog_path):
    runtime = CanvasToolRuntime(lambda _command: pytest.fail("unexpected dispatch"), "tx", catalog_path=catalog_path)
    assert runtime.describe("search_canvas_library").read_only
    result = runtime.execute("search_canvas_library", {"query": "Ｄａｔａｂａｓｅ", "limit": 1}, _context())
    assert result["status"] == "success"
    assert result["data"]["has_more"] is True
    assert result["data"]["items"] == [{
        "kind": "symbol", "id": "database", "zh": "数据库", "en": "Database",
        "categories": ["architecture", "data"], "version": 1,
    }]
    result = runtime.execute(
        "search_canvas_library", {"query": "数据库", "kind": "template", "category": "data"}, _context(),
    )
    assert [item["id"] for item in result["data"]["items"]] == ["database-replica"]
    assert "diagram" not in result["data"]["items"][0]
    for args in ({"category": "missing"}, {"limit": True}, {"limit": 21}):
        assert runtime.execute("search_canvas_library", args, _context())["data"]["error_type"] == "param_invalid"


def test_library_diagram_and_insert_validations_preserve_write_and_refinement_contracts(catalog_path):
    calls = []

    def dispatch(command):
        calls.append(command)
        data = {
            "inserted_ids": ["new-store"], "diagnostics": ["Overlapping nodes: new-store, new-peer"],
        } if command.name == "create_diagram" else {}
        command.finish({"status": "success", "data": data})

    runtime = CanvasToolRuntime(dispatch, "tx", catalog_path=catalog_path)
    insert = {"base_revision": "r", "operations": [{"type": "insert_symbol", "symbol_id": "database", "y": 20}]}
    assert runtime.execute("edit_canvas", insert, _context())["status"] == "error"
    assert not calls
    insert["operations"][0]["x"] = 10
    assert runtime.execute("edit_canvas", insert, _context())["status"] == "success"

    request = {"base_revision": "r2", "format": "library", "diagram": {
        "category": "architecture",
        "groups": [{"id": "cloud", "label": "云"}, {"id": "subnet", "label": "子网", "parent": "cloud"}],
        "nodes": [{"id": "store", "label": "订单", "group": "subnet", "symbol_id": "missing"}],
        "edges": [],
    }}
    assert runtime.execute("create_diagram", request, _context())["status"] == "error"
    request["diagram"]["nodes"][0]["symbol_id"] = "database"
    request["diagram"]["edges"] = [{"source": "store", "target": "missing"}]
    assert runtime.execute("create_diagram", request, _context())["status"] == "error"
    request["diagram"]["edges"] = []
    created = runtime.execute("create_diagram", request, _context())
    assert created["status"] == "success"
    assert "layout diagnostics" in created["data"]["refinement"]
    assert len(calls) == 2
    assert calls[1].arguments == request
    assert {item["function"]["name"] for item in runtime.definitions()} == {"get_canvas_state", "edit_canvas"}
    refinement = {"base_revision": "r3", "operations": [{"type": "move", "id": "old-node", "x": 100, "y": 100}]}
    assert runtime.execute("edit_canvas", refinement, _context())["status"] == "error"
    assert len(calls) == 2
    refinement["operations"][0]["id"] = "new-store"
    assert runtime.execute("edit_canvas", refinement, _context())["status"] == "success"


def test_canvas_state_keeps_library_semantics_without_vector_payloads():
    elements = [
        {"id": "outer", "type": "group"},
        {"id": "inner", "type": "group", "groupId": "outer"},
        {"id": "vpc", "groupId": "outer", "nemoRegion": {"label": "VPC"}},
        {"id": "subnet", "groupId": "inner", "nemoRegion": {"label": "Subnet"}},
        {"id": "title", "groupId": "inner", "nemoRegionTitle": True, "text": "Private subnet"},
        {"id": "db", "groupId": "inner", "nemoSymbol": {"id": "database", "svg": "private-vector-data"}},
    ]
    state = canvas_state("doc", "rev", elements, [{"id": "db"}], ids=["db"])
    assert state["selection"] == [{"id": "db", "text": "", "symbol_id": "database", "region_id": "subnet"}]
    assert state["elements"][0]["region_id"] == "subnet"
    assert state["elements"][1]["id"] == "subnet"
    assert state["elements"][1]["region_id"] == "vpc"
    assert state["elements"][1]["title_id"] == "title"
    assert state["elements"][1]["text"] == "Private subnet"
    assert "private-vector-data" not in json.dumps(state)
