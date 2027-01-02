"""Trusted usage calibration, bounded state and conservative fallbacks."""
import copy
import json
from unittest.mock import Mock

import pytest

from app.agent.agent import Agent
from app.agent.agent_context import AgentContext
from app.agent.agent_interface import AgentCallbacks
from app.conversation.consolidator import Consolidator
from app.conversation.request_preparer import (
    ConsolidatingRequestPreparer,
    _messages_digest,
    _tools_digest,
)
from app.conversation.usage_calibration import TrustedUsage, UsageCalibrationStore
from app.runtime.cancellation import CancellationToken
from test_agent_runtime import Model, Tools, USER


@pytest.fixture
def setup(monkeypatch):
    monkeypatch.setattr("app.conversation.context_manager.get_context_window_for_model", lambda _: 10000)
    gateway = Mock()
    gateway.chat_stream.side_effect = lambda *a, **k: iter([
        {"type": "text", "delta": "Summary of earlier work."},
        {"type": "done"},
    ])
    memory = Mock()
    consolidator = Consolidator(gateway, memory)
    preparer = ConsolidatingRequestPreparer(consolidator)
    return preparer, consolidator, gateway, memory


def request(messages, *, tools=None, session="session", identity="model:default", token=None):
    from app.agent.request_context import RequestContext
    return RequestContext(
        messages, tools, session, "trace", 0, "normal",
        token or CancellationToken(), usage_identity=identity,
    )


def seed(store, messages, *, prompt_tokens=100, identity="model:default",
         tools=None, session="session"):
    store.set(TrustedUsage(
        session_id=session,
        request_id="trace:0",
        identity=identity,
        message_count=len(messages),
        prefix_digest=_messages_digest(messages),
        tools_digest=_tools_digest(tools),
        prompt_tokens=prompt_tokens,
    ))


def test_append_only_request_reuses_confirmed_input_usage(setup):
    preparer, consolidator, _, _ = setup
    base = [{"role": "system", "content": "fixed"}, {"role": "user", "content": "first"}]
    seed(consolidator.usage_store, base, prompt_tokens=120)
    grown = base + [
        {"role": "assistant", "content": "answer"},
        {"role": "user", "content": "follow up"},
    ]
    calls = []
    def forbidden_cost(messages, tools=None):
        calls.append(1)
        raise AssertionError("full estimate should not run for an append-only hit")
    preparer._cost = forbidden_cost

    prepared = preparer.prepare(request(grown))
    assert prepared.messages == grown
    assert calls == []
    preparer.record_usage(0, {"prompt_tokens": 222, "completion_tokens": 9, "total_tokens": 231})
    records = consolidator.usage_store.snapshot()
    assert list(records) == ["session"]
    record = records["session"]
    assert record.prompt_tokens == 222
    assert record.message_count == len(grown)
    assert record.prefix_digest == _messages_digest(grown)
    assert record.tools_digest == _tools_digest(None)
    assert not hasattr(record, "messages")


@pytest.mark.parametrize("case", ["identity", "tools", "reordered", "shortened"])
def test_mismatch_or_unconfirmed_prefix_falls_back_to_full_estimate(setup, case):
    preparer, consolidator, _, _ = setup
    base = [
        {"role": "system", "content": "fixed"},
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "answer"},
    ]
    tools = [{"type": "function", "function": {"name": "read"}}] if case == "tools" else None
    seed(
        consolidator.usage_store, base, prompt_tokens=10,
        identity="model:other" if case == "identity" else "model:default",
        tools=tools,
    )
    candidate = base + [{"role": "user", "content": "next"}]
    if case == "reordered":
        candidate = [base[0], base[2], base[1], {"role": "user", "content": "next"}]
    elif case == "shortened":
        candidate = base[:2]
    original_cost = preparer._cost
    calls = []
    def counted_cost(messages, tools=None):
        calls.append(1)
        return original_cost(messages, tools)
    preparer._cost = counted_cost
    candidate_tools = None if case == "tools" else tools
    prepared = preparer.prepare(request(candidate, tools=candidate_tools))
    assert prepared.messages == candidate
    assert calls, "mismatched calibration must use the full conservative estimate"
    assert consolidator.usage_store.snapshot() == {}


def test_missing_or_invalid_usage_never_updates_record(setup):
    preparer, consolidator, _, _ = setup
    messages = [{"role": "user", "content": "hello"}]
    preparer.prepare(request(messages))
    for usage in (None, {}, {"completion_tokens": 5}, {"prompt_tokens": 0},
                  {"prompt_tokens": -3}, {"prompt_tokens": True},
                  {"prompt_tokens": "100"}, {"total_tokens": 99}):
        preparer.prepare(request(messages))
        preparer.record_usage(0, usage)
        assert consolidator.usage_store.snapshot() == {}
    # Out-of-order sequence does not commit.
    preparer.prepare(request(messages))
    preparer.record_usage(5, {"prompt_tokens": 50})
    assert consolidator.usage_store.snapshot() == {}
    # Committing when no request is pending is a no-op.
    preparer.record_usage(0, {"prompt_tokens": 50})
    assert consolidator.usage_store.snapshot() == {}


def test_near_threshold_rechecks_with_full_estimate(setup):
    preparer, consolidator, _, _ = setup
    base = [{"role": "system", "content": "fixed"}, {"role": "user", "content": "first"}]
    # threshold = 5600; calibrated cost lands inside the 112-token safety margin.
    seed(consolidator.usage_store, base, prompt_tokens=5500)
    candidate = base + [{"role": "user", "content": "x"}]
    original_cost = preparer._cost
    calls = []
    def counted_cost(messages, tools=None):
        calls.append(1)
        return original_cost(messages, tools)
    preparer._cost = counted_cost
    preparer.prepare(request(candidate))
    assert calls, "calibrated estimate near the trigger line must be rechecked"


def test_compressed_request_record_does_not_cover_uncompressed_history(setup):
    preparer, consolidator, gateway, memory = setup
    messages = [
        {"role": "system", "content": "fixed instructions"},
        {"role": "developer", "content": "fixed developer"},
    ] + [
        {"role": role, "content": "old history " * 250}
        for _ in range(10) for role in ("user", "assistant")
    ] + [{"role": "user", "content": "latest request"}]
    original = copy.deepcopy(messages)
    compressed = preparer.prepare(request(messages))
    assert len(compressed.messages) < len(messages)
    preparer.record_usage(0, {"prompt_tokens": 777})
    record = consolidator.usage_store.snapshot()["session"]
    assert record.prefix_digest == _messages_digest(compressed.messages)
    assert record.message_count == len(compressed.messages)

    # A fresh run expands the authoritative full history again: the compressed
    # record must not be treated as an append-only prefix.
    fresh = ConsolidatingRequestPreparer(consolidator)
    grown = original + [{"role": "user", "content": "another"}]
    result = fresh.prepare(request(grown))
    assert len(result.messages) < len(grown)
    assert gateway.chat_stream.call_count == 2
    assert memory.add.call_count == 2


def test_usage_store_is_bounded_lru_and_forgettable():
    store = UsageCalibrationStore(max_sessions=2)
    for sid, tokens in (("a", 10), ("b", 20)):
        store.set(TrustedUsage(sid, "r", "id", 1, "digest", "tools", tokens))
    store.set(TrustedUsage("c", "r", "id", 1, "digest", "tools", 30))
    assert list(store.snapshot()) == ["b", "c"]
    assert store.take("b").prompt_tokens == 20
    assert store.take("b") is None
    store.forget("c")
    assert store.snapshot() == {}
    store.set(TrustedUsage("d", "r", "id", 1, "digest", "tools", 40))
    store.clear()
    assert len(store) == 0


def test_sessions_do_not_share_calibration_records(setup):
    preparer_a, consolidator, _, _ = setup
    messages = [{"role": "user", "content": "shared start"}]
    seed(consolidator.usage_store, messages, prompt_tokens=10, session="a")
    seed(consolidator.usage_store, messages, prompt_tokens=20, session="b")
    preparer_a.prepare(request(messages, session="a"))
    assert set(consolidator.usage_store.snapshot()) == {"b"}
    other = ConsolidatingRequestPreparer(consolidator)
    # Session b still has its own record and can consume it.
    original_cost = other._cost
    calls = []
    def counted(messages, tools=None):
        calls.append(1)
        return original_cost(messages, tools)
    other._cost = counted
    other.prepare(request(messages, session="b"))
    assert calls == []
    assert consolidator.usage_store.snapshot() == {}


class UsageModel(Model):
    def __init__(self, *responses, identity="test-provider:model-a", **kwargs):
        super().__init__(*responses, **kwargs)
        self.identity = identity

    def usage_identity(self):
        return self.identity


def _done(usage=None, **extra):
    event = {"type": "done", **extra}
    if usage is not None:
        event["usage"] = usage
    return event


def test_agent_loop_records_only_confirmed_done_usage(setup):
    preparer, consolidator, _, _ = setup
    model = UsageModel(
        [{"type": "tool_call", "id": "1", "name": "read", "arguments": {"value": [1]}},
         _done({"prompt_tokens": 40, "completion_tokens": 5, "total_tokens": 45})],
        [{"type": "text", "delta": "answer"},
         _done({"prompt_tokens": 75, "completion_tokens": 2, "total_tokens": 77})],
    )
    agent = Agent(
        AgentContext(llm_gateway=model, registry=Tools(), request_preparer=preparer),
        USER, session_id="session",
    )
    result = agent.run_sync()
    assert result["ok"]
    assert len(model.requests) == 2
    record = consolidator.usage_store.snapshot()["session"]
    assert record.prompt_tokens == 75
    assert record.identity == "test-provider:model-a"
    sent_messages, sent_tools = model.requests[-1]
    assert record.message_count == len(sent_messages)
    assert record.prefix_digest == _messages_digest(sent_messages)
    assert record.tools_digest == _tools_digest(sent_tools)


def test_agent_loop_missing_done_usage_clears_calibration(setup):
    preparer, consolidator, _, _ = setup
    messages = [{"role": "user", "content": "run"}]
    seed(consolidator.usage_store, messages, prompt_tokens=10, session="session")
    model = UsageModel([{"type": "text", "delta": "answer"}, _done()])
    result = Agent(
        AgentContext(llm_gateway=model, registry=Tools(), request_preparer=preparer),
        messages, session_id="session",
    ).run_sync()
    assert result["ok"]
    assert consolidator.usage_store.snapshot() == {}


@pytest.mark.parametrize("mode", ["error", "cancel", "error_with_usage"])
def test_failed_or_cancelled_request_does_not_update_or_retry(setup, mode):
    preparer, consolidator, _, _ = setup
    messages = [{"role": "user", "content": "run"}]
    seed(consolidator.usage_store, messages, prompt_tokens=10, session="session")
    token = CancellationToken()
    callbacks = None
    if mode == "error":
        response = [{"type": "error", "message": "provider failed"}]
    elif mode == "error_with_usage":
        response = [{"type": "error", "message": "context length exceeded",
                     "usage": {"prompt_tokens": 999}}]
    else:
        response = [{"type": "text", "delta": "partial"}]
        callbacks = AgentCallbacks(on_text_chunk=lambda _delta: token.cancel())
    model = UsageModel(response)
    ctx = AgentContext(
        llm_gateway=model, registry=Tools(), request_preparer=preparer,
        cancel_token=token, callbacks=callbacks or AgentCallbacks.silent(),
    )
    result = Agent(ctx, messages, session_id="session").run_sync()
    assert result["status"] == ("cancelled" if mode == "cancel" else "error")
    assert len(model.requests) == 1
    assert consolidator.usage_store.snapshot() == {}


def test_agent_loop_model_switch_starts_full_estimate(setup):
    preparer, consolidator, _, _ = setup
    model_a = UsageModel([{"type": "text", "delta": "a"},
                          _done({"prompt_tokens": 50})])
    result_a = Agent(
        AgentContext(llm_gateway=model_a, registry=Tools(), request_preparer=preparer),
        USER, session_id="session",
    ).run_sync()
    assert result_a["ok"]
    old_record = consolidator.usage_store.snapshot()["session"]
    assert old_record.identity == "test-provider:model-a"

    preparer_b = ConsolidatingRequestPreparer(consolidator)
    original_cost = preparer_b._cost
    calls = []
    def counted(messages, tools=None):
        calls.append(1)
        return original_cost(messages, tools)
    preparer_b._cost = counted
    model_b = UsageModel([{"type": "text", "delta": "b"},
                          _done({"prompt_tokens": 60})], identity="test-provider:model-b")
    messages = copy.deepcopy(result_a["messages"]) + [{"role": "user", "content": "next"}]
    result_b = Agent(
        AgentContext(llm_gateway=model_b, registry=Tools(), request_preparer=preparer_b),
        messages, session_id="session",
    ).run_sync()
    assert result_b["ok"]
    assert calls, "model switch must not reuse the previous model's calibrated input"
    assert consolidator.usage_store.snapshot()["session"].identity == "test-provider:model-b"


def test_gateway_usage_identity_reflects_provider_protocol_and_model():
    from app.llm.llm_gateway import LLMGateway
    from app.llm.runtime_config import GatewayConfig
    first = LLMGateway(config=GatewayConfig(
        model="model-a", provider="openai", base_url="https://example.invalid",
        api_key="key", api_protocol="auto",
    ))
    second = LLMGateway(config=GatewayConfig(
        model="model-b", provider="openai", base_url="https://example.invalid",
        api_key="key", api_protocol="auto",
    ))
    assert first.usage_identity() != second.usage_identity()
    assert "model-a" in first.usage_identity()
    assert "openai" in first.usage_identity()


def test_consolidator_forget_usage_and_deleted_session_hooks():
    from types import SimpleNamespace
    from unittest.mock import patch

    from app.ui.chat_session_controller import ChatSessionController
    from app.ui.settings_pages.archived_page import ArchivedPage

    consolidator = Consolidator(Mock(), Mock())
    seed(consolidator.usage_store,
         [{"role": "user", "content": "hi"}], prompt_tokens=30, session="s1")
    seed(consolidator.usage_store,
         [{"role": "user", "content": "hi"}], prompt_tokens=30, session="s2")
    assert set(consolidator.usage_store.snapshot()) == {"s1", "s2"}
    consolidator.forget_usage("s1")
    assert set(consolidator.usage_store.snapshot()) == {"s2"}

    fake_forget = Mock()
    controller_like = SimpleNamespace(_consolidator=SimpleNamespace(forget_usage=fake_forget))
    ChatSessionController.forget_session_usage(controller_like, "s3")
    fake_forget.assert_called_once_with("s3")

    page = SimpleNamespace(
        _sessions=Mock(), _on_changed=Mock(), _on_session_deleted=Mock(),
        reload=Mock(), _make_row=Mock(),
    )
    with patch("app.ui.settings_pages.archived_page.ask_confirmation", return_value=True):
        ArchivedPage._purge(page, "sid-1", "Title")
    page._sessions.delete.assert_called_once_with("sid-1")
    page._on_session_deleted.assert_called_once_with("sid-1")
    page._on_changed.assert_called_once_with()
