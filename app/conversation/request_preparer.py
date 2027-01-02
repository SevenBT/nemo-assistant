"""Per-run compression views; persisted history always belongs to the Agent loop."""
from __future__ import annotations

import copy
import hashlib
import json

from app.agent.request_context import (
    PreparedRequest, RequestContext, check_cancelled, validate_messages,
)
from app.conversation.agent_hooks import _api_dicts_to_messages
from app.conversation.consolidator import Consolidator
from app.conversation.usage_calibration import TrustedUsage


def _token_view(value):
    """Normalize image payloads and keep opaque provider fields for estimation."""
    if isinstance(value, dict):
        return {
            k: ("[image]" if k == "image_url" else _token_view(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_token_view(v) for v in value]
    return value


def _canonical(value) -> str:
    return json.dumps(
        _token_view(value), ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )


def _digest(value) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _messages_digest(messages: list[dict]) -> str:
    return _digest(messages)


def _tools_digest(tools: list[dict] | None) -> str:
    return _digest(tools)


class ConsolidatingRequestPreparer:
    """Reuse a summary until newly generated context crosses the threshold again.

    Instances belong to one run. System/developer messages, the newest user
    message and the newest complete protocol group are mandatory. All surviving
    messages are copied verbatim, including provider metadata and image blocks.
    Confirmed provider input usage from the previous request in the same
    session may calibrate an append-only candidate; any mismatch falls back to
    a full conservative estimate.
    """

    def __init__(self, consolidator: Consolidator, usage_store=None):
        self._consolidator = consolidator
        if usage_store is None:
            usage_store = getattr(consolidator, "usage_store", None)
        self._usage_store = usage_store
        self._source: list[dict] = []
        self._view: list[dict] | None = None
        self._summaries: dict[str, str] = {}
        self._pending: dict | None = None

    def _cost(self, messages: list[dict], tools: list[dict] | None = None) -> int:
        # Include opaque provider fields and tool schemas in the estimate.
        # Image payloads remain intact; their provider-specific token cost is
        # not inferable locally (the context manager replaces them with a marker).
        return self._consolidator.context_manager.count_tokens(json.dumps(
            _token_view({"messages": messages, "tools": tools}), ensure_ascii=False,
        ))

    def _messages_estimate(self, messages: list[dict]) -> int:
        if not messages:
            return 0
        return self._consolidator.context_manager.count_tokens(
            json.dumps(_token_view(messages), ensure_ascii=False)
        )

    @staticmethod
    def _groups(messages: list[dict]) -> list[list[int]]:
        groups = []
        for index, message in enumerate(messages):
            if message["role"] == "tool":
                groups[-1].append(index)
            else:
                groups.append([index])
        return groups

    @staticmethod
    def _view_with_summary(messages: list[dict], kept: set[int], summary: str) -> list[dict]:
        result = [copy.deepcopy(message) for index, message in enumerate(messages) if index in kept]
        # Keep the original leading instructions first.
        position = 0
        while position < len(result) and result[position]["role"] in ("system", "developer"):
            position += 1
        result.insert(position, {"role": "system", "content": "[以下是之前对话的摘要]\n" + summary})
        return result

    def _calibrated_cost(
        self,
        view: list[dict],
        tools: list[dict] | None,
        record: TrustedUsage | None,
        identity: str,
        tools_digest: str,
        manager,
    ) -> tuple[int, bool]:
        if record is not None and identity and record.identity == identity \
                and record.tools_digest == tools_digest \
                and len(view) >= record.message_count \
                and _messages_digest(view[:record.message_count]) == record.prefix_digest:
            added = view[record.message_count:]
            estimate = record.prompt_tokens + self._messages_estimate(added)
            return estimate, True
        return self._cost(view, tools), False

    def _finalize(
        self,
        request: RequestContext,
        view: list[dict],
        identity: str,
        tools_digest: str,
    ) -> PreparedRequest:
        check_cancelled(request.cancel_token)
        self._pending = {
            "session_id": request.session_id,
            "request_id": f"{request.trace_id}:{request.seq}",
            "seq": request.seq,
            "identity": identity,
            "message_count": len(view),
            "prefix_digest": _messages_digest(view),
            "tools_digest": tools_digest,
        }
        return PreparedRequest(view, copy.deepcopy(request.tools))

    def record_usage(self, seq: int | None, usage: dict | None) -> None:
        """Record provider-confirmed input usage for the last prepared request.

        Only called after a successful done response. Missing/invalid input
        counts keep the store empty so the next request uses a full estimate.
        """
        pending = self._pending
        if pending is None:
            return
        if seq is not None and pending.get("seq") != seq:
            self._pending = None
            return
        self._pending = None
        if not isinstance(usage, dict):
            return
        prompt = usage.get("prompt_tokens")
        if isinstance(prompt, bool) or not isinstance(prompt, int) or prompt <= 0:
            return
        store = self._usage_store
        if store is None or not pending["session_id"]:
            return
        store.set(TrustedUsage(
            session_id=pending["session_id"],
            request_id=pending["request_id"],
            identity=pending["identity"],
            message_count=pending["message_count"],
            prefix_digest=pending["prefix_digest"],
            tools_digest=pending["tools_digest"],
            prompt_tokens=prompt,
        ))

    def prepare(self, request: RequestContext) -> PreparedRequest:
        check_cancelled(request.cancel_token)
        messages = copy.deepcopy(request.messages)
        validate_messages(messages)
        manager = self._consolidator.context_manager
        threshold = int(manager.usable_tokens * 0.7)
        view = messages
        if self._view is not None and messages[:len(self._source)] == self._source:
            view = copy.deepcopy(self._view) + messages[len(self._source):]

        record = None
        if self._usage_store is not None and request.session_id:
            record = self._usage_store.take(request.session_id)
        identity = request.usage_identity or f"model:{getattr(manager, 'model', 'default')}"
        tools_digest = _tools_digest(request.tools)
        cost, calibrated = self._calibrated_cost(
            view, request.tools, record, identity, tools_digest, manager,
        )
        if calibrated:
            # Near the trigger line, re-check with the full conservative
            # estimate so estimation error cannot silently skip compression.
            margin = max(64, threshold // 50)
            if abs(cost - threshold) <= margin:
                cost = max(cost, self._cost(view, request.tools))
        if cost <= threshold:
            return self._finalize(request, view, identity, tools_digest)

        budget = self._consolidator.target_tokens
        groups = self._groups(messages)
        pinned = {index for index, m in enumerate(messages) if m["role"] in ("system", "developer")}
        user_index = next((i for i in range(len(messages)-1, -1, -1) if messages[i]["role"] == "user"), None)
        if user_index is not None:
            pinned.add(user_index)
        if groups:
            pinned.update(groups[-1])
        # Preserve a group as a unit even if mandatory positions grow later.
        for group in groups:
            if pinned.intersection(group):
                pinned.update(group)
        kept = set(pinned)
        if self._cost(self._view_with_summary(messages, kept, ""), request.tools) >= budget:
            raise ValueError("Mandatory context exceeds the compression budget; start a new conversation or reduce the input")
        reserve = max(1, budget // 5)
        for group in reversed(groups):
            candidate = kept.union(group)
            if self._cost(self._view_with_summary(messages, candidate, ""), request.tools) <= budget-reserve:
                kept = candidate
        dropped = [message for index, message in enumerate(messages) if index not in kept]
        if not dropped:
            raise ValueError("Context exceeds the request budget and has no safely compressible history")
        fingerprint = hashlib.sha256(json.dumps(
            dropped, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
        ).encode("utf-8")).hexdigest()
        summary = self._summaries.get(fingerprint)
        fresh = summary is None
        if fresh:
            available = budget - self._cost(self._view_with_summary(messages, kept, ""), request.tools)
            summary = self._consolidator.summarize(
                _api_dicts_to_messages(dropped), max_tokens=max(1, available),
                cancel_token=request.cancel_token,
            )
        check_cancelled(request.cancel_token)
        if not summary or not summary.strip():
            raise ValueError("Context summary and fallback are empty")
        # JSON escaping and instruction labels also consume the shared budget.
        summary_tokens = manager.count_tokens(summary)
        while summary_tokens > 0:
            view = self._view_with_summary(messages, kept, manager.truncate_text(summary, summary_tokens))
            over = self._cost(view, request.tools) - budget
            if over <= 0:
                break
            summary_tokens -= max(1, over)
        if summary_tokens <= 0:
            raise ValueError("No room for a valid context summary")
        validate_messages(view)
        check_cancelled(request.cancel_token)
        if fresh:
            self._consolidator.archive(summary, request.session_id, request.cancel_token)
            self._summaries[fingerprint] = summary
        self._source = copy.deepcopy(messages)
        self._view = copy.deepcopy(view)
        return self._finalize(request, view, identity, tools_digest)
