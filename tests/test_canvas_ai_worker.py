"""Canvas AI requests stay isolated from canvas mutation and validate first."""

import json

import pytest

from app.canvas.ai_worker import CanvasAIWorker, validate_canvas_ai_response
from app.i18n import t


class FakeGateway:
    def __init__(self, events):
        self.events = events
        self.request = None

    def chat_stream(self, messages, *, tools, cancel_token, trace_id, stream_timeout):
        self.request = {
            "messages": messages,
            "tools": tools,
            "cancel_token": cancel_token,
            "trace_id": trace_id,
            "stream_timeout": stream_timeout,
        }
        for event in self.events:
            yield event


class SequencedFakeGateway:
    def __init__(self, event_batches):
        self.event_batches = event_batches
        self.requests = []

    def chat_stream(self, messages, *, tools, cancel_token, trace_id, stream_timeout):
        self.requests.append(
            {
                "messages": [message.copy() for message in messages],
                "tools": tools,
                "cancel_token": cancel_token,
                "trace_id": trace_id,
                "stream_timeout": stream_timeout,
            }
        )
        for event in self.event_batches[len(self.requests) - 1]:
            yield event


def _response_text(response):
    return json.dumps(response, ensure_ascii=False)


def _run_worker(qtbot, gateway, *, context=None):
    worker = CanvasAIWorker(
        gateway,
        conversation=[{"role": "user", "content": "Earlier request"}],
        user_prompt="Move this node",
        context=context or {},
    )
    chunks = []
    worker.delta.connect(chunks.append)
    with qtbot.waitSignal(worker.completed, timeout=3000) as completed:
        worker.start()
    worker.wait()
    return completed.args[0], chunks


def test_worker_streams_json_and_uses_shared_gateway_without_tools(qtbot):
    response = {
        "kind": "response",
        "message": "Moved the selected node.",
        "operations": [{"type": "move", "id": "node-1", "x": 40, "y": 80}],
    }
    content = _response_text(response)
    gateway = FakeGateway(
        [
            {"type": "text", "delta": content[:20]},
            {"type": "text", "delta": content[20:]},
            {"type": "done"},
        ]
    )

    result, chunks = _run_worker(
        qtbot,
        gateway,
        context={"elements": [{"id": "node-1", "text": "A"}]},
    )

    assert result == response
    assert "".join(chunks) == content
    assert gateway.request["tools"] is None
    assert gateway.request["cancel_token"] is not None
    assert gateway.request["trace_id"]
    assert gateway.request["stream_timeout"] > 0
    messages = gateway.request["messages"]
    assert [item["role"] for item in messages] == ["system", "user", "user"]
    assert "node-1" in messages[0]["content"]
    assert messages[-1]["content"] == "Move this node"


def test_worker_accepts_json_fence_and_clarification(qtbot):
    response = {"kind": "clarification", "message": "要改成什么颜色？"}
    gateway = FakeGateway(
        [{"type": "text", "delta": "```json\n" + _response_text(response) + "\n```"}, {"type": "done"}]
    )

    result, _ = _run_worker(qtbot, gateway)

    assert result == response


def test_worker_does_not_retry_valid_first_response(qtbot):
    response = {"kind": "response", "message": "Done", "operations": []}
    content = _response_text(response)
    gateway = SequencedFakeGateway(
        [[{"type": "text", "delta": content}, {"type": "done"}]]
    )
    worker = CanvasAIWorker(gateway, [], "Summarize the canvas", {})
    completed = []
    failed = []
    retrying = []
    resets = []
    worker.completed.connect(completed.append)
    worker.failed.connect(failed.append)
    worker.retrying.connect(lambda: retrying.append(True))
    worker.discardStreamingResponse.connect(lambda: resets.append(True))

    with qtbot.waitSignal(worker.finished, timeout=3000):
        worker.start()
    worker.wait()

    assert completed == [response]
    assert failed == []
    assert retrying == []
    assert resets == []
    assert len(gateway.requests) == 1


def test_worker_repairs_invalid_operation_once_with_original_request_and_context(qtbot):
    invalid = {
        "kind": "response",
        "message": "Moved it",
        "operations": [{"type": "align", "ids": ["node-1"]}],
    }
    corrected = {
        "kind": "response",
        "message": "Moved it",
        "operations": [{"type": "move", "id": "node-1", "x": 4, "y": 8}],
    }
    invalid_content = _response_text(invalid)
    corrected_content = _response_text(corrected)
    gateway = SequencedFakeGateway(
        [
            [{"type": "text", "delta": invalid_content}, {"type": "done"}],
            [{"type": "text", "delta": corrected_content}, {"type": "done"}],
        ]
    )
    context = {"elements": [{"id": "node-1", "text": "A"}]}
    worker = CanvasAIWorker(
        gateway,
        [{"role": "user", "content": "Earlier request"}],
        "Move this node",
        context,
    )
    completed = []
    failed = []
    retrying = []
    resets = []
    worker.completed.connect(completed.append)
    worker.failed.connect(failed.append)
    worker.retrying.connect(lambda: retrying.append(True))
    worker.discardStreamingResponse.connect(lambda: resets.append(True))

    with qtbot.waitSignal(worker.finished, timeout=3000):
        worker.start()
    worker.wait()

    assert completed == [corrected]
    assert failed == []
    assert retrying == [True]
    assert resets == [True]
    assert len(gateway.requests) == 2
    first_messages = gateway.requests[0]["messages"]
    retry_messages = gateway.requests[1]["messages"]
    assert retry_messages[:3] == first_messages
    assert retry_messages[1] == {"role": "user", "content": "Earlier request"}
    assert retry_messages[2] == {"role": "user", "content": "Move this node"}
    assert retry_messages[3] == {"role": "assistant", "content": invalid_content}
    repair_instruction = retry_messages[4]["content"]
    assert retry_messages[4]["role"] == "user"
    assert "unsupported operation" in repair_instruction
    assert "kind=clarification or kind=response" in repair_instruction
    assert "create_mindmap, create_flowchart, add_text, add_shape, add_mind_child" in repair_instruction
    assert "update_text, move, set_style, delete" in repair_instruction
    assert all(request["tools"] is None for request in gateway.requests)


def test_worker_rejects_second_invalid_response_and_discards_both_streams(qtbot):
    invalid_responses = [
        {
            "kind": "response",
            "message": "First attempt",
            "operations": [{"type": "align", "ids": ["node-1"]}],
        },
        {
            "kind": "response",
            "message": "Second attempt",
            "operations": [{"type": "distribute", "ids": ["node-1"]}],
        },
    ]
    gateway = SequencedFakeGateway(
        [
            [
                {"type": "text", "delta": _response_text(response)},
                {"type": "done"},
            ]
            for response in invalid_responses
        ]
    )
    worker = CanvasAIWorker(gateway, [], "Update the canvas", {})
    completed = []
    failed = []
    retrying = []
    resets = []
    worker.completed.connect(completed.append)
    worker.failed.connect(failed.append)
    worker.retrying.connect(lambda: retrying.append(True))
    worker.discardStreamingResponse.connect(lambda: resets.append(True))

    with qtbot.waitSignal(worker.finished, timeout=3000):
        worker.start()
    worker.wait()

    assert completed == []
    assert failed == [t("canvas.ai.responseRejected")]
    assert retrying == [True]
    assert resets == [True, True]
    assert len(gateway.requests) == 2


@pytest.mark.parametrize(
    "operation,allowed_ids",
    [
        ({"type": "delete", "id": "node-1"}, []),
        ({"type": "delete", "id": "node-2"}, ["node-1"]),
        ({"type": "update_text", "id": "node-1", "text": "B", "extra": True}, ["node-1"]),
        ({"type": "set_style", "id": "node-1", "fill": "red"}, ["node-1"]),
        ({"type": "set_style", "id": "node-1", "opacity": 1.5}, ["node-1"]),
        ({"type": "align", "ids": ["node-1", "node-2"], "alignment": "left"}, ["node-1", "node-2"]),
        ({"type": "distribute", "ids": ["node-1", "node-2", "node-3"], "axis": "horizontal"}, ["node-1", "node-2", "node-3"]),
        ({"type": "add_shape", "shape": "unsupported", "x": 0, "y": 0, "width": 20, "height": 20}, []),
        ({"type": "add_shape", "shape": "rectangle", "x": 0, "y": 0, "width": 0, "height": 20}, []),
        ({"type": "add_shape", "shape": "rectangle", "x": 0, "y": 0, "width": 20, "height": 2001}, []),
        ({"type": "add_text", "text": "A", "x": float("inf"), "y": 2}, []),
        ({"type": "run_python", "code": "print(1)"}, ["node-1"]),
    ],
)
def test_rejects_unsupported_or_unauthorized_operations(operation, allowed_ids):
    response = {"kind": "response", "message": "Done", "operations": [operation]}

    with pytest.raises(ValueError):
        validate_canvas_ai_response(
            response,
            allowed_ids=set(allowed_ids),
        )


def test_canvas_can_target_nested_element_ids_supplied_in_context(qtbot):
    valid = {"type": "delete", "id": "node-1"}
    response = {"kind": "response", "message": "Removed it", "operations": [valid]}
    gateway = FakeGateway(
        [{"type": "text", "delta": _response_text(response)}, {"type": "done"}]
    )

    result, _ = _run_worker(
        qtbot,
        gateway,
        context={"elements": [{"id": "parent", "children": [{"id": "node-1"}]}]},
    )

    assert result["operations"] == [valid]


def test_mind_child_operation_requires_a_context_mind_parent_and_is_prompted(qtbot):
    operation = {"type": "add_mind_child", "parent_id": "mind-root", "text": "Metrics"}
    response = {"kind": "response", "message": "Added Metrics.", "operations": [operation]}
    gateway = FakeGateway(
        [{"type": "text", "delta": _response_text(response)}, {"type": "done"}]
    )
    context = {
        "elements": [{
            "id": "mind-root",
            "type": "mind",
            "children": [{"id": "existing-child", "type": "mind_child"}],
        }]
    }

    result, _ = _run_worker(qtbot, gateway, context=context)

    assert result["operations"] == [operation]
    system_prompt = gateway.request["messages"][0]["content"]
    assert "add_mind_child" in system_prompt
    assert 'Allowed mind-map parent IDs: ["existing-child", "mind-root"]' in system_prompt


@pytest.mark.parametrize(
    "context",
    [
        {"elements": [{"id": "geometry-1", "type": "geometry"}]},
        {"elements": [{"id": "mind-root", "type": "mind", "children": [
            {"id": "geometry-child", "type": "geometry"},
        ]}]},
    ],
)
def test_mind_child_rejects_geometry_parent_ids(context):
    response = {
        "kind": "response",
        "message": "Added topic.",
        "operations": [{"type": "add_mind_child", "parent_id": "geometry-1" if context["elements"][0]["type"] == "geometry" else "geometry-child", "text": "Topic"}],
    }
    from app.canvas.ai_worker import _context_mind_parent_ids

    with pytest.raises(ValueError, match="mind-map parent"):
        validate_canvas_ai_response(
            response,
            allowed_ids={"geometry-1", "mind-root", "geometry-child"},
            allowed_mind_ids=_context_mind_parent_ids(context),
        )


def test_empty_operations_cannot_claim_a_canvas_change():
    response = {"kind": "response", "message": "Added the child.", "operations": []}

    with pytest.raises(ValueError, match="without providing an operation"):
        validate_canvas_ai_response(response, allowed_ids=set())


def test_empty_operations_can_explain_an_unrepresented_change():
    response = {
        "kind": "response",
        "message": "I cannot represent that request with the supported canvas operations.",
        "operations": [],
    }

    assert validate_canvas_ai_response(response, allowed_ids=set()) == response


def test_response_rejects_extra_top_level_fields():
    response = {"kind": "clarification", "message": "Which color?", "operations": []}

    with pytest.raises(ValueError, match="unsupported fields"):
        validate_canvas_ai_response(response, allowed_ids=set())


def test_text_reply_does_not_require_target_elements():
    response = {"kind": "response", "message": "Done", "operations": []}

    assert validate_canvas_ai_response(response, allowed_ids=set()) == response


def test_embedded_image_data_is_removed_from_model_context(qtbot):
    response = {"kind": "clarification", "message": "Which color?"}
    gateway = FakeGateway(
        [{"type": "text", "delta": _response_text(response)}, {"type": "done"}]
    )
    image_data = "data:image/png;base64,private-pixels"
    worker = CanvasAIWorker(
        gateway,
        conversation=[{"role": "system", "content": "drop this role"}, {"role": "user", "content": "Earlier"}],
        user_prompt="Help",
        context={"elements": [{"id": "image-1", "url": image_data}]},
    )

    with qtbot.waitSignal(worker.completed, timeout=3000):
        worker.start()
    worker.wait()

    messages = gateway.request["messages"]
    assert [item["role"] for item in messages] == ["system", "user", "user"]
    assert image_data not in messages[0]["content"]
    assert "embedded image omitted" in messages[0]["content"]


@pytest.mark.parametrize("allowed_ids", [set(), {"selected-node"}])
def test_all_supported_creation_operations_are_accepted(allowed_ids):
    operations = [
        {"type": "create_mindmap", "markdown": "# Topic\n- Child"},
        {"type": "create_flowchart", "mermaid": "flowchart TD\nA-->B"},
        {"type": "add_text", "text": "Note", "x": -12, "y": 18.5},
        {
            "type": "add_shape",
            "shape": "rectangle",
            "x": 10,
            "y": 20,
            "width": 200,
            "height": 80,
            "text": "Start",
        },
    ]

    validated = validate_canvas_ai_response(
        {"kind": "response", "message": "Created", "operations": operations},
        allowed_ids=allowed_ids,
    )

    assert validated["operations"] == operations


def test_ai_operations_accept_the_adapter_limits_at_the_boundary():
    operations = [
        {"type": "create_mindmap", "markdown": "m" * 10_000},
        {"type": "create_flowchart", "mermaid": "f" * 10_000},
        {"type": "add_text", "text": "t" * 2_000, "x": 100_000, "y": -100_000},
        {
            "type": "add_shape",
            "shape": "rectangle",
            "x": 100_000,
            "y": -100_000,
            "width": 2_000,
            "height": 2_000,
            "text": "s" * 2_000,
        },
        {"type": "update_text", "id": "node-1", "text": "u" * 2_000},
        {"type": "move", "id": "node-1", "x": -100_000, "y": 100_000},
    ]

    validated = validate_canvas_ai_response(
        {"kind": "response", "message": "Accepted", "operations": operations},
        allowed_ids={"node-1"},
    )

    assert validated["operations"] == operations


@pytest.mark.parametrize(
    "operation,allowed_ids",
    [
        ({"type": "create_mindmap", "markdown": "m" * 10_001}, []),
        ({"type": "create_flowchart", "mermaid": "f" * 10_001}, []),
        ({"type": "add_text", "text": "t" * 2_001, "x": 0, "y": 0}, []),
        (
            {
                "type": "add_shape",
                "shape": "rectangle",
                "x": 0,
                "y": 0,
                "width": 20,
                "height": 20,
                "text": "s" * 2_001,
            },
            [],
        ),
        ({"type": "update_text", "id": "node-1", "text": "u" * 2_001}, ["node-1"]),
        ({"type": "move", "id": "node-1", "x": 100_001, "y": 0}, ["node-1"]),
        ({"type": "add_text", "text": "Note", "x": -100_001, "y": 0}, []),
    ],
)
def test_ai_operations_reject_values_above_the_adapter_limits(operation, allowed_ids):
    with pytest.raises(ValueError):
        validate_canvas_ai_response(
            {"kind": "response", "message": "Done", "operations": [operation]},
            allowed_ids=set(allowed_ids),
        )


def test_gateway_error_does_not_complete_with_operations(qtbot):
    gateway = FakeGateway([{"type": "error", "message": "offline"}])
    worker = CanvasAIWorker(gateway, [], "Create a map", {})
    failed = []
    completed = []
    worker.failed.connect(failed.append)
    worker.completed.connect(completed.append)

    with qtbot.waitSignal(worker.finished, timeout=3000):
        worker.start()
    worker.wait()

    assert failed == ["offline"]
    assert completed == []


def test_incomplete_stream_fails_without_returning_operations(qtbot):
    gateway = FakeGateway([{"type": "text", "delta": '{"kind":"response"}'}])
    worker = CanvasAIWorker(gateway, [], "Create a map", {})
    failed = []
    completed = []
    worker.failed.connect(failed.append)
    worker.completed.connect(completed.append)

    with qtbot.waitSignal(worker.finished, timeout=3000):
        worker.start()
    worker.wait()

    assert failed == ["The Canvas AI response ended before completion"]
    assert completed == []

