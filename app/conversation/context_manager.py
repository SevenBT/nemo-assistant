"""
ContextManager — 轻量 token 预算估算和上下文窗口管理。

使用固定的字符类型权重进行保守估算，不加载本地分词器或词表。
支持动态上下文窗口管理（从模型 metadata 读取真实窗口大小）。
"""
from __future__ import annotations

import json
import logging
import math
import re
import unicodedata
from functools import lru_cache
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.models.message import Message

logger = logging.getLogger(__name__)

MAX_CONSOLIDATION_RATIO = 0.1

# 轻量估算权重（初始参考来自离线拟合；只用于本地预算判断，不代表精确账单计数）。
_HAN_PER_CHAR = 1.322
_LATIN_WORD = 0.912
_DIGIT_PER_CHAR = 0.647
_SPACE_PER_CHAR = 0.400
_PUNCT_PER_CHAR = 0.439
_OTHER_UNICODE_PER_CHAR = 1.186
# 高密度/长 ASCII 段与未知 Unicode 使用保守的 UTF-8 字节长度估计。
_BYTE_GUARD_PER_BYTE = 0.8
_LONG_ASCII_SEGMENT = 24
_LONG_SPACE_RUN = 8
_LONG_SPACE_RUN_RATE = 0.1
_WORD_EXTRA_PER_CHAR = 0.55
_WORD_TAIL_RATE = 0.75

# 模型到上下文窗口的映射（单位：tokens）
_MODEL_CONTEXT_WINDOW = {
    # OpenAI
    "gpt-4o": 128000,
    "gpt-4-turbo": 128000,
    "gpt-4-32k": 32768,
    "gpt-4": 8192,
    "gpt-3.5-turbo-16k": 16385,
    "gpt-3.5-turbo": 16385,
    # Anthropic Claude 3.x
    "claude-3-opus": 200000,
    "claude-3-sonnet": 200000,
    "claude-3-haiku": 200000,
    "claude-3.5-sonnet": 200000,
    # Anthropic Claude 4.x
    "claude-4-opus": 200000,
    "claude-4-sonnet": 200000,
    "claude-4-haiku": 200000,
    # DeepSeek
    "deepseek-v4": 128000,
    "deepseek-chat": 32000,
    # Default fallback
    "default": 128000,
}


def _is_han(ch: str) -> bool:
    code = ord(ch)
    return (
        0x4E00 <= code <= 0x9FFF
        or 0x3400 <= code <= 0x4DBF
        or 0xF900 <= code <= 0xFAFF
        or 0x20000 <= code <= 0x2FA1F
        or 0x30000 <= code <= 0x323AF
    )


@lru_cache(maxsize=4096)
def _non_ascii_kind(ch: str) -> int:
    """0 = Han, 1 = byte-guarded symbol/format/mark, 2 = other Unicode."""
    if _is_han(ch):
        return 0
    code = ord(ch)
    if (
        code in (0x200D, 0xFE0E, 0xFE0F, 0x20E3)
        or 0xFE00 <= code <= 0xFE0F
    ):
        return 1
    category = unicodedata.category(ch)
    if category[0] in ("S", "C") or category == "Mn":
        return 1
    return 2


def _latin_run_cost(length: int) -> float:
    if length <= 4:
        return _LATIN_WORD
    if length <= 12:
        return _LATIN_WORD + _WORD_EXTRA_PER_CHAR * (length - 4)
    return max(_LATIN_WORD + _WORD_EXTRA_PER_CHAR * (length - 4), _WORD_TAIL_RATE * length)


def _punct_run_cost(length: int) -> float:
    if length <= 4:
        return _PUNCT_PER_CHAR * length
    return max(_PUNCT_PER_CHAR * length, _BYTE_GUARD_PER_BYTE * length - 0.5)


def _space_run_cost(length: int) -> float:
    if length <= _LONG_SPACE_RUN:
        return _SPACE_PER_CHAR * length
    return _SPACE_PER_CHAR * _LONG_SPACE_RUN + _LONG_SPACE_RUN_RATE * (length - _LONG_SPACE_RUN)


# The order matters: non-ASCII runs first, then whitespace, then long dense
# ASCII guards, then single-class ASCII runs.
_TOKEN_RE = re.compile(r"[^\x00-\x7f]+|\s+|[!-~]{24,}|[A-Za-z]+|[0-9]+|[^\sA-Za-z0-9]+")


def _non_ascii_run_cost(segment: str) -> float:
    total = 0.0
    i = 0
    n = len(segment)
    while i < n:
        kind = _non_ascii_kind(segment[i])
        j = i + 1
        while j < n and _non_ascii_kind(segment[j]) == kind:
            j += 1
        if kind == 0:
            total += _HAN_PER_CHAR * (j - i)
        elif kind == 1:
            total += _BYTE_GUARD_PER_BYTE * len(segment[i:j].encode("utf-8"))
        else:
            total += _OTHER_UNICODE_PER_CHAR * (j - i)
        i = j
    return total


def estimate_tokens(text: str) -> int:
    """Conservatively estimate token budget for a text string.

    Returns a deterministic, prefix-monotonic estimate suitable for budget
    decisions. It is intentionally not a provider-exact tokenizer count.
    """
    if not text:
        return 0
    total = 0.0
    for match in _TOKEN_RE.finditer(text):
        token = match.group()
        code = ord(token[0])
        if code >= 128:
            total += _non_ascii_run_cost(token)
        elif token[0].isspace():
            total += _space_run_cost(len(token))
        elif code >= 33 and code <= 126 and len(token) >= _LONG_ASCII_SEGMENT:
            total += _BYTE_GUARD_PER_BYTE * len(token)
        elif 65 <= code <= 90 or 97 <= code <= 122:
            total += _latin_run_cost(len(token))
        elif 48 <= code <= 57:
            total += _DIGIT_PER_CHAR * len(token)
        else:
            total += _punct_run_cost(len(token))
    if total <= 0:
        return 1
    return max(1, math.ceil(total - 1e-9))


def get_context_window_for_model(model: str) -> int:
    """
    获取模型的上下文窗口大小。

    Args:
        model: 模型名称

    Returns:
        上下文窗口大小（tokens）
    """
    window = _MODEL_CONTEXT_WINDOW.get("default")
    for prefix, size in _MODEL_CONTEXT_WINDOW.items():
        if model.startswith(prefix):
            window = size
            break

    logger.debug(f"[ContextManager] Model '{model}' context window: {window} tokens")
    return window


def count_tokens(text: str, model: str = "default") -> int:
    """Estimate the token budget for ``text`` (model is accepted for API compatibility)."""
    del model
    return estimate_tokens(text)


def content_to_text(content: str | list | None) -> str:
    """Extract multimodal text without tokenizing or exposing image data URLs."""
    if not isinstance(content, list):
        return content or ""
    parts = []
    for part in content:
        if not isinstance(part, dict):
            continue
        if part.get("type") == "text":
            parts.append(part.get("text") or "")
        elif part.get("type") == "image_url":
            parts.append("[image]")
    return "\n".join(parts)


def message_to_token_text(m: "Message") -> str:
    """
    提取单条消息用于 token 计数的全部文本。

    包含：
    - message.content
    - tool_calls 的 arguments
    - tool_calls 的 result

    Args:
        m: Message 对象

    Returns:
        用于计数的完整文本
    """
    parts = [content_to_text(m.content)]

    # 包含 tool_calls 的参数和结果
    for tc in getattr(m, "tool_calls", None) or []:
        args = getattr(tc, "arguments", None)
        result = getattr(tc, "result", None)
        if args:
            parts.append(json.dumps(args, ensure_ascii=False))
        if result:
            parts.append(json.dumps(result, ensure_ascii=False))

    return "\n".join(p for p in parts if p)


def count_messages_tokens(messages: list["Message"], model: str = "default") -> int:
    """
    计算一组消息的总 token 数量。

    Args:
        messages: Message 列表
        model: 模型名称

    Returns:
        总 token 数量
    """
    total_text = "\n".join(message_to_token_text(m) for m in messages)
    return count_tokens(total_text, model)


def _strip_incomplete_tail(text: str) -> str:
    while text:
        code = ord(text[-1])
        if 0xD800 <= code <= 0xDFFF:
            text = text[:-1]
            continue
        break
    return text


class ContextManager:
    """
    上下文窗口管理器。

    职责：
    1. 保守估算消息的 token 数量
    2. 根据模型动态设置上下文窗口阈值
    3. 判断是否需要压缩旧消息
    """

    def __init__(self, model: str = "default", reserve_ratio: float = 0.2):
        """
        Args:
            model: 模型名称（用于确定窗口大小）
            reserve_ratio: 为 completion 保留的窗口比例（默认 20%）
        """
        self.model = model
        self.reserve_ratio = reserve_ratio
        self._max_context = get_context_window_for_model(model)

        # 实际可用窗口 = 总窗口 - 保留给 completion 的部分
        self._usable_context = int(self._max_context * (1 - reserve_ratio))

        logger.info(
            f"[ContextManager] Initialized for model '{model}': "
            f"max={self._max_context}, usable={self._usable_context}, "
            f"reserve={int(self._max_context * reserve_ratio)} tokens"
        )

    def count_tokens(self, text: str) -> int:
        """估算文本的 token 预算。"""
        return count_tokens(text, self.model)

    @property
    def usable_tokens(self) -> int:
        return self._usable_context

    def count_messages_tokens(self, messages: list["Message"]) -> int:
        """估算一组消息的 token 预算。"""
        return count_messages_tokens(messages, self.model)

    def consolidation_budget(self, target_ratio: float = MAX_CONSOLIDATION_RATIO) -> int:
        """压缩结果的总预算，最多占模型总上下文的 10%（包含摘要）。"""
        if not 0 < target_ratio <= MAX_CONSOLIDATION_RATIO:
            raise ValueError("target_ratio must be greater than 0 and at most 0.1")
        return int(self._max_context * target_ratio)

    def truncate_text(self, text: str, max_tokens: int) -> str:
        """按 token 预算截断文本，不保留截断处不完整的 Unicode 字符。"""
        if max_tokens <= 0 or not text:
            return ""
        if self.count_tokens(text) <= max_tokens:
            return _strip_incomplete_tail(text)
        low, high = 0, len(text)
        while low < high:
            mid = (low + high + 1) // 2
            if self.count_tokens(text[:mid]) <= max_tokens:
                low = mid
            else:
                high = mid - 1
        return _strip_incomplete_tail(text[:low])

    def should_consolidate(self, messages: list["Message"], threshold_ratio: float = 0.7) -> bool:
        """
        判断是否需要压缩消息。

        Args:
            messages: 当前消息列表
            threshold_ratio: 触发压缩的阈值比例（默认 70%）

        Returns:
            True 如果需要压缩
        """
        current_tokens = self.count_messages_tokens(messages)
        threshold = int(self._usable_context * threshold_ratio)

        if current_tokens > threshold:
            logger.info(
                f"[ContextManager] Token count {current_tokens} exceeds threshold {threshold} "
                f"({threshold_ratio*100:.0f}% of {self._usable_context})"
            )
            return True

        return False

    def calculate_keep_count(
        self,
        messages: list["Message"],
        target_ratio: float = MAX_CONSOLIDATION_RATIO,
        min_keep: int = 4,
        reserved_tokens: int = 0,
    ) -> int:
        """
        计算需要保留多少条最近的消息。

        Args:
            messages: 消息列表
            target_ratio: 占模型总上下文的目标比例（默认且最多 10%）
            min_keep: 期望至少保留的消息数（默认 4），预算优先
            reserved_tokens: 为摘要等额外内容预留的 token 数量

        Returns:
            应该保留的消息数量
        """
        target_tokens = max(0, self.consolidation_budget(target_ratio) - reserved_tokens)

        # 只保留预算内的连续近期消息，不能把越过预算的消息也算进去。
        # 对完整后缀计数，将消息之间的换行也纳入预算。
        keep_count = 0
        for i in range(len(messages) - 1, -1, -1):
            if self.count_messages_tokens(messages[i:]) > target_tokens:
                break
            keep_count = len(messages) - i

        # 预算切分不能留下失去对应 assistant tool_calls 的工具结果。
        while keep_count and messages[len(messages) - keep_count].role == "tool":
            keep_count -= 1

        if keep_count < min(min_keep, len(messages)):
            logger.debug("[ContextManager] Token budget limits retained messages to %d", keep_count)
        return keep_count
