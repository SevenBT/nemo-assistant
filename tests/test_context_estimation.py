"""Lightweight token-budget estimation and Unicode-safe truncation tests."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from app.conversation.context_manager import (
    ContextManager,
    count_messages_tokens,
    count_tokens,
    estimate_tokens,
    message_to_token_text,
)
from app.conversation.request_preparer import ConsolidatingRequestPreparer
from app.models.message import Message, MessageRole, ToolCall


def test_context_manager_import_and_use_never_load_tiktoken():
    repo_root = Path(__file__).resolve().parents[1]
    code = (
        "import builtins, sys\n"
        "real_import = builtins.__import__\n"
        "def guarded(name, *args, **kwargs):\n"
        "    if name == 'tiktoken' or name.startswith('tiktoken.') or name.startswith('tiktoken_ext'):\n"
        "        raise AssertionError('tiktoken imported: ' + name)\n"
        "    return real_import(name, *args, **kwargs)\n"
        "builtins.__import__ = guarded\n"
        "import app.conversation.context_manager as cm\n"
        "manager = cm.ContextManager('gpt-4o')\n"
        "assert manager.count_tokens('hello 你好') > 0\n"
        "assert manager.truncate_text('hello 你好', 4)\n"
        "print('ok', 'tiktoken' in sys.modules, hasattr(cm, '_encodings'), hasattr(cm, 'get_encoding_for_model'))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    assert result.stdout.strip() == "ok False False False"


@pytest.mark.parametrize(
    "text",
    [
        "hello world " * 20,
        "今天天气不错，我们一起去公园散步吧。" * 10,
        "def hello_world(user_id: int) -> dict:\n    return {'ok': True}\n" * 5,
        json.dumps({"role": "user", "content": "hello 你好 " * 12}, ensure_ascii=False),
    ],
)
def test_estimate_is_positive_and_prefix_monotonic(text):
    assert estimate_tokens("") == 0
    assert count_tokens(text) > 0
    previous = 0
    step = max(1, len(text) // 120)
    for end in list(range(step, len(text), step)) + [len(text)]:
        current = estimate_tokens(text[:end])
        assert current >= previous
        previous = current


def test_long_identifiers_encoded_strings_dense_symbols_and_emoji_stay_conservative():
    # Long unbroken ASCII runs must not collapse into one word token.
    assert estimate_tokens("a" * 100) >= 70
    assert estimate_tokens("A1b2C3d4" * 100) >= 600
    assert estimate_tokens("Q" * 120 + "==") >= 80
    assert estimate_tokens("0123456789" * 100) >= 600
    assert estimate_tokens("!@#$%^&*()_+-=[]{}|;:,.<>?/" * 20) >= 300
    # Emoji and ZWJ sequences are byte-guarded rather than treated as one symbol.
    assert estimate_tokens("😀😃😄😁😆😅😂🤣😊😇") >= 28
    assert estimate_tokens("👨‍👩‍👧‍👦") >= 18
    assert estimate_tokens("🇨🇳🇺🇸🇯🇵") >= 16
    # Chinese text keeps the fitted per-character budget.
    assert estimate_tokens("你好世界" * 10) >= 50
    # Giant tool output scales linearly and remains conservative.
    large = "x" * 50000
    assert estimate_tokens(large) >= 35000


def test_message_text_and_tool_payloads_are_counted():
    msg = Message(
        role=MessageRole.ASSISTANT,
        content="",
        tool_calls=[ToolCall(
            id="1", name="read_file",
            arguments={"path": "notes/a.md"},
            result={"content": "x" * 2000},
        )],
    )
    text = message_to_token_text(msg)
    assert "notes/a.md" in text and "x" * 2000 in text
    assert count_messages_tokens([msg]) > 1000
    assert count_messages_tokens([Message(content="你好世界")]) > 0


def test_image_payloads_do_not_inflate_estimates():
    msg = Message(role=MessageRole.USER, content=[
        {"type": "text", "text": "describe this image"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64," + "A" * 20000}},
    ])
    assert message_to_token_text(msg).endswith("[image]")
    assert count_messages_tokens([msg]) < 100


@pytest.mark.parametrize("max_tokens", [1, 5, 11, 50, 200])
def test_truncate_text_is_unicode_safe_and_within_budget(max_tokens):
    manager = ContextManager()
    text = "你好，世界。😀👨‍👩‍👧‍👦 café e\u0301 " * 30
    truncated = manager.truncate_text(text, max_tokens)
    assert text.startswith(truncated)
    assert manager.count_tokens(truncated) <= max_tokens
    assert "\ufffd" not in truncated
    truncated.encode("utf-8")  # valid UTF-8 (no lone surrogate)
    if truncated:
        # Truncation keeps the longest affordable Unicode-character prefix.
        next_char = text[len(truncated):len(truncated) + 1]
        if next_char:
            assert manager.count_tokens(truncated + next_char) > max_tokens


def test_truncate_text_handles_zero_negative_and_short_text():
    manager = ContextManager()
    assert manager.truncate_text("hello", 0) == ""
    assert manager.truncate_text("hello", -3) == ""
    assert manager.truncate_text("hello", 100) == "hello"
    assert manager.truncate_text("", 10) == ""


def test_preserved_context_thresholds_and_budget_are_unchanged(monkeypatch):
    monkeypatch.setattr("app.conversation.context_manager.get_context_window_for_model", lambda _: 1000)
    manager = ContextManager()
    assert manager.usable_tokens == 800
    assert manager.consolidation_budget() == 100
    # Trigger strictly above 70% of the usable input budget.
    threshold = int(manager.usable_tokens * 0.7)
    under = Message(content="a" * 10)
    assert manager.count_messages_tokens([under]) < threshold
    assert not manager.should_consolidate([under])
    # Build deterministic text slightly over and under the threshold.
    text = "word " * 1000
    tokens = manager.count_tokens(text)
    assert tokens > threshold
    assert manager.should_consolidate([Message(content=text)])


def test_summary_truncation_remains_monotonic_for_preparer():
    preparer_cost = lambda manager, text: manager.count_tokens(text)
    manager = ContextManager()
    long_summary = "摘要内容。" * 1000
    truncated = manager.truncate_text(long_summary, 100)
    assert preparer_cost(manager, truncated) <= 100
    assert len(truncated) < len(long_summary)
