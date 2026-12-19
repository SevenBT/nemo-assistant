"""Reuse the application's tool execution gates, retries and formatting."""
from __future__ import annotations

import copy
import json
import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from app.agent.contracts import (
    ToolDescriptor, ToolExecutionContext, ToolFailureKind, ToolResult,
)
from app.conversation.constants import get_builtin_tools_instruction
from app.conversation.context_manager import count_tokens
from app.tools.base import BuiltinTool
from app.tools.registry import ToolRegistry


logger = logging.getLogger(__name__)
LOAD_TOOLSET = "load_toolset"


@dataclass(frozen=True)
class ToolGroup:
    id: str
    summary: str
    tool_ids: tuple[str, ...]


CHAT_CORE_TOOLS = ("web_search", "fetch_url")
CHAT_TOOL_GROUPS = (
    ToolGroup("canvas", "Create a new Canvas diagram from this chat", ("create_canvas_from_chat",)),
    ToolGroup("notes", "Find, read and manage notes", ("note",)),
    ToolGroup("files", "Work with local files", ("list_dir", "find_files", "grep", "read_file", "save_file")),
    ToolGroup("clipboard_tools", "Use the clipboard", ("clipboard",)),
    ToolGroup("personal_memory", "View or manage long-term memories", ("memory",)),
    ToolGroup("scheduling", "Work with scheduled tasks or reminders", ("scheduled_task", "reminder")),
    ToolGroup("local_automation", "Use local automation", ("exec", "run_python")),
    ToolGroup("model_consultation", "Ask other configured models for a second opinion", ("multi_model_consult",)),
)


class RegistryToolRuntime:
    def __init__(self, registry: ToolRegistry):
        self._registry = registry

    def definitions(self) -> list[dict]:
        return self._registry.get_openai_functions()

    def describe(self, name: str) -> ToolDescriptor | None:
        tool = self._registry.get(name)
        return ToolDescriptor(name, tool.read_only) if tool is not None else None

    def execute(
        self, name: str, arguments: dict, context: ToolExecutionContext,
    ) -> ToolResult:
        # Legacy tools receive session metadata only in their execution copy.
        params = copy.deepcopy(arguments)
        if context.session_id:
            params["_session_id"] = context.session_id
        result = self._registry.execute(name, params, cancel_token=context.cancel_token)
        if result.get("status") == "error":
            result = copy.deepcopy(result)
            data = result.setdefault("data", {})
            try:
                data["error_type"] = ToolFailureKind(data.get("error_type")).value
            except (ValueError, TypeError):
                data["error_type"] = ToolFailureKind.RUNTIME.value
        return result

    def format_result(self, result: ToolResult) -> str:
        return ToolRegistry.format_result(result)


class ScopedRegistryToolRuntime(RegistryToolRuntime):
    """A run's active tools and the additional capability groups permitted by its host."""

    def __init__(
        self,
        registry: ToolRegistry,
        *,
        initial_tool_ids: tuple[str, ...],
        loadable_groups: tuple[ToolGroup, ...] = (),
        loaded_tool_ids: tuple[str, ...] = (),
        retain_loaded_tools: Callable[[tuple[str, ...]], None] | None = None,
    ):
        super().__init__(registry)
        self._initial_tool_ids = initial_tool_ids
        self._groups = {group.id: group for group in loadable_groups}
        self._loadable_ids = frozenset(tool_id for group in loadable_groups for tool_id in group.tool_ids)
        self._loaded_ids = dict.fromkeys(
            tool_id for tool_id in loaded_tool_ids if tool_id in self._loadable_ids
        )
        self._retain_loaded_tools = retain_loaded_tools

    def _available_tool(self, name: str) -> BuiltinTool | None:
        tool = self._registry.get(name)
        return tool if tool is not None and tool.enabled and tool.unavailable_reason is None else None

    def _catalog(self) -> dict[str, tuple[str, ...]]:
        catalog = {}
        for group in self._groups.values():
            tool_ids = tuple(name for name in group.tool_ids if self._available_tool(name) is not None)
            if tool_ids:
                catalog[group.id] = tool_ids
        return catalog

    def _active_tool(self, name: str) -> BuiltinTool | None:
        if name in self._initial_tool_ids or name in self._loaded_ids:
            return self._available_tool(name)
        return None

    def _active_definitions(self, tool_ids: Iterable[str]) -> list[dict]:
        definitions = []
        for name in tool_ids:
            tool = self._active_tool(name)
            if tool is None:
                continue
            definition = tool.to_openai_function()
            instructions = get_builtin_tools_instruction([name]).strip()
            if instructions:
                definition["function"]["description"] += "\n\n" + instructions
            definitions.append(definition)
        return definitions

    def definitions(self) -> list[dict]:
        initial = self._active_definitions(self._initial_tool_ids)
        loaded = self._active_definitions(name for name in self._loaded_ids if name not in self._initial_tool_ids)
        catalog = self._catalog()
        directory = ""
        loader = []
        if catalog:
            directory = " | ".join(
                f"{group_id} ({', '.join(tool_ids)}) — {self._groups[group_id].summary}"
                for group_id, tool_ids in catalog.items()
            )
            loader.append({
                "type": "function",
                "function": {
                    "name": LOAD_TOOLSET,
                    "description": (
                        "Load the tools needed for the current user request. Request capability group IDs "
                        "or specific tool names. The tools become callable on the next model request. "
                        "Available groups are " + directory
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "targets": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 8},
                        },
                        "required": ["targets"],
                        "additionalProperties": False,
                    },
                },
            })
        if logger.isEnabledFor(logging.DEBUG):
            try:
                estimates = {
                    "initial": count_tokens(json.dumps(initial, ensure_ascii=False)) if initial else 0,
                    "directory": count_tokens(directory),
                    "loader_with_directory": count_tokens(json.dumps(loader, ensure_ascii=False)) if loader else 0,
                    "loaded": count_tokens(json.dumps(loaded, ensure_ascii=False)) if loaded else 0,
                }
            except Exception:
                logger.debug("Scoped tool token estimation unavailable", exc_info=True)
            else:
                logger.debug(
                    "Scoped tools: initial=%d loaded=%d estimated_tokens=%s",
                    len(initial), len(loaded), estimates,
                )
        return [*initial, *loader, *loaded]

    def describe(self, name: str) -> ToolDescriptor | None:
        if name == LOAD_TOOLSET and self._groups:
            return ToolDescriptor(name, read_only=False)
        tool = self._active_tool(name)
        return ToolDescriptor(name, tool.read_only) if tool is not None else None

    def execute(self, name: str, arguments: dict, context: ToolExecutionContext) -> ToolResult:
        if name == LOAD_TOOLSET and self._groups:
            return self._load(arguments)
        if self._active_tool(name) is None:
            return self._error(ToolFailureKind.PERMISSION, "This tool is unavailable in this context.")
        return super().execute(name, arguments, context)

    @staticmethod
    def _error(kind: ToolFailureKind, message: str) -> ToolResult:
        return {"status": "error", "data": {"error_type": kind.value, "message": message, "retryable": False}}

    def _load(self, arguments: dict) -> ToolResult:
        targets = arguments.get("targets")
        if (
            arguments.keys() != {"targets"}
            or not isinstance(targets, list)
            or not 1 <= len(targets) <= 8
            or any(not isinstance(target, str) or not target for target in targets)
        ):
            return self._error(ToolFailureKind.PARAM_INVALID, "Provide one to eight capability group IDs or tool names.")
        catalog = self._catalog()
        available_ids = {name for names in catalog.values() for name in names}
        requested_ids = []
        for target in targets:
            if target in catalog:
                requested_ids.extend(catalog[target])
            elif target in available_ids:
                requested_ids.append(target)
            else:
                return self._error(ToolFailureKind.PARAM_INVALID, "A requested tool is unavailable. Use a group or tool from the current directory.")

        requested_ids = list(dict.fromkeys(requested_ids))
        new_ids = tuple(name for name in requested_ids if name not in self._loaded_ids)
        if new_ids and self._retain_loaded_tools is not None:
            try:
                self._retain_loaded_tools(new_ids)
            except (OSError, LookupError):
                return self._error(ToolFailureKind.RUNTIME, "Could not save the loaded tools for this chat.")
        self._loaded_ids.update(dict.fromkeys(new_ids))
        return {
            "status": "success",
            "data": {
                "loaded": list(new_ids),
                "already_loaded": [name for name in requested_ids if name not in new_ids],
            },
        }
