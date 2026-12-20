"""Scoped Agent tools for the note workspace's current Markdown file."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any

from app.agent.contracts import ToolDescriptor, ToolExecutionContext, ToolFailureKind, ToolResult


_MAX_QUERY_LENGTH = 500
_MAX_NOTE_CONTENT_LENGTH = 500_000
_MAX_TITLE_LENGTH = 200
_MAX_SEARCH_RESULTS = 10
_MAX_PREVIEW_LENGTH = 500


class NoteAgentRuntime:
    """Expose note-scoped reads and revision-checked writes to AgentLoop.

    ``apply_content`` receives the revision captured in the tool arguments and
    the proposed Markdown. The workspace callback owns the GUI-thread handoff
    and must reject a stale revision before applying the edit.
    """

    def __init__(
        self,
        note_mgr,
        get_current_snapshot: Callable[[], Mapping[str, Any] | None],
        apply_content: Callable[[int, str], Any],
        create_note: Callable[[str, str], Any] | None = None,
    ):
        self._notes = note_mgr
        self._get_current_snapshot = get_current_snapshot
        self._apply_content = apply_content
        self._create_note = create_note

    def definitions(self) -> list[dict]:
        return [
            self._definition(
                "read_current_note",
                "Read the title and current unsaved Markdown of the note open in the workspace.",
                {},
                [],
            ),
            self._definition(
                "search_notes",
                "Search note titles and Markdown content. Results contain short previews and no file paths.",
                {
                    "query": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": _MAX_QUERY_LENGTH,
                        "description": "Words to find in note titles or content.",
                    }
                },
                ["query"],
            ),
            self._definition(
                "replace_current_note",
                "Replace the current note Markdown as one undoable edit. Use the revision returned by read_current_note. The workspace rejects edits based on a stale revision.",
                {
                    "base_revision": {
                        "type": "integer",
                        "minimum": 0,
                        "description": "Current editor revision returned by read_current_note.",
                    },
                    "content": {
                        "type": "string",
                        "maxLength": _MAX_NOTE_CONTENT_LENGTH,
                        "description": "Complete replacement Markdown for the open note.",
                    },
                },
                ["base_revision", "content"],
            ),
            self._definition(
                "create_note",
                "Create a new Markdown note in the note vault.",
                {
                    "title": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": _MAX_TITLE_LENGTH,
                    },
                    "content": {
                        "type": "string",
                        "maxLength": _MAX_NOTE_CONTENT_LENGTH,
                    },
                },
                ["title", "content"],
            ),
        ]

    @staticmethod
    def _definition(name: str, description: str, properties: dict, required: list[str]) -> dict:
        parameters = {
            "type": "object",
            "properties": properties,
            "additionalProperties": False,
        }
        if required:
            parameters["required"] = required
        return {
            "type": "function",
            "function": {"name": name, "description": description, "parameters": parameters},
        }

    def describe(self, name: str) -> ToolDescriptor | None:
        if name == "read_current_note" or name == "search_notes":
            return ToolDescriptor(name, read_only=True)
        if name in {"replace_current_note", "create_note"}:
            return ToolDescriptor(name, read_only=False)
        return None

    def execute(
        self, name: str, arguments: dict, context: ToolExecutionContext,
    ) -> ToolResult:
        if self.describe(name) is None:
            return self._error("This note tool is unavailable.", ToolFailureKind.TOOL_NOT_FOUND)
        if context.cancel_token.is_cancelled():
            return self._error("The note request was cancelled.", ToolFailureKind.RUNTIME)
        if not isinstance(arguments, dict):
            return self._error("Tool arguments must be an object.", ToolFailureKind.PARAM_INVALID)

        try:
            if name == "read_current_note":
                self._require_keys(arguments, set())
                return self._read_current_note()
            if name == "search_notes":
                self._require_keys(arguments, {"query"})
                return self._search_notes(arguments["query"])
            if name == "replace_current_note":
                self._require_keys(arguments, {"base_revision", "content"})
                if context.cancel_token.is_cancelled():
                    return self._error("The note request was cancelled.", ToolFailureKind.RUNTIME)
                return self._replace_current_note(arguments["base_revision"], arguments["content"])
            self._require_keys(arguments, {"title", "content"})
            if context.cancel_token.is_cancelled():
                return self._error("The note request was cancelled.", ToolFailureKind.RUNTIME)
            return self._create_new_note(arguments["title"], arguments["content"])
        except (KeyError, TypeError, ValueError) as exc:
            return self._error(str(exc), ToolFailureKind.PARAM_INVALID)
        except Exception:
            return self._error("The note operation failed.", ToolFailureKind.RUNTIME)

    @staticmethod
    def _require_keys(arguments: dict, required: set[str]) -> None:
        if set(arguments) != required:
            raise ValueError("Tool arguments contain missing or unsupported fields.")

    def _read_current_note(self) -> ToolResult:
        snapshot = self._get_current_snapshot()
        if not isinstance(snapshot, Mapping):
            return self._error("Select a Markdown note before using note tools.", ToolFailureKind.RUNTIME)
        content = snapshot.get("content")
        title = snapshot.get("title")
        revision = snapshot.get("revision")
        note_id = snapshot.get("id")
        if (
            not isinstance(content, str)
            or not isinstance(title, str)
            or isinstance(revision, bool)
            or not isinstance(revision, int)
            or revision < 0
            or isinstance(note_id, bool)
            or not isinstance(note_id, int)
        ):
            return self._error("The current note snapshot is unavailable.", ToolFailureKind.RUNTIME)
        if len(content) > _MAX_NOTE_CONTENT_LENGTH:
            return self._error("The current note is too large to send to the Agent.", ToolFailureKind.PARAM_INVALID)
        return {
            "status": "success",
            "data": {"id": note_id, "title": title, "revision": revision, "content": content},
        }

    def _search_notes(self, query: Any) -> ToolResult:
        if not isinstance(query, str) or not query.strip() or len(query) > _MAX_QUERY_LENGTH:
            return self._error("query must contain 1 to 500 characters.", ToolFailureKind.PARAM_INVALID)
        matches = self._notes.search_notes(query.strip(), note_types=["note", "todo", "daily"])
        results = []
        for note in matches[:_MAX_SEARCH_RESULTS]:
            results.append({
                "id": int(note.id),
                "title": str(note.title)[:_MAX_TITLE_LENGTH],
                "preview": " ".join(str(note.content).split())[:_MAX_PREVIEW_LENGTH],
            })
        return {"status": "success", "data": {"notes": results, "count": len(results)}}

    def _replace_current_note(self, base_revision: Any, content: Any) -> ToolResult:
        if isinstance(base_revision, bool) or not isinstance(base_revision, int) or base_revision < 0:
            return self._error("base_revision must be a non-negative integer.", ToolFailureKind.PARAM_INVALID)
        if not isinstance(content, str) or len(content) > _MAX_NOTE_CONTENT_LENGTH:
            return self._error("content is invalid or exceeds the 500000 character limit.", ToolFailureKind.PARAM_INVALID)
        result = self._apply_content(base_revision, content)
        if isinstance(result, Mapping):
            status = result.get("status")
            if status == "success":
                return {"status": "success", "data": {"message": "The current note was updated."}}
            return self._error(
                "The note changed while the Agent was working. Read it again before retrying.",
                ToolFailureKind.RUNTIME,
            )
        if result is True:
            return {"status": "success", "data": {"message": "The current note was updated."}}
        if isinstance(result, str) and result:
            return self._error(
                "The note changed while the Agent was working. Read it again before retrying.",
                ToolFailureKind.RUNTIME,
            )
        return self._error(
            "The note changed while the Agent was working. Read it again before retrying.",
            ToolFailureKind.RUNTIME,
        )

    def _create_new_note(self, title: Any, content: Any) -> ToolResult:
        if not isinstance(title, str) or not title.strip() or len(title) > _MAX_TITLE_LENGTH:
            return self._error("title must contain 1 to 200 characters.", ToolFailureKind.PARAM_INVALID)
        if not isinstance(content, str) or len(content) > _MAX_NOTE_CONTENT_LENGTH:
            return self._error("content is invalid or exceeds the 500000 character limit.", ToolFailureKind.PARAM_INVALID)
        if self._create_note is None:
            created = self._notes.create(title=title.strip(), content=content, note_type="note")
        else:
            created = self._create_note(title.strip(), content)
        if isinstance(created, Mapping):
            note_id = created.get("id")
            note_title = created.get("title", title.strip())
        else:
            note_id = getattr(created, "id", None)
            note_title = getattr(created, "title", title.strip())
        if isinstance(note_id, bool) or not isinstance(note_id, int):
            return self._error("The new note could not be indexed.", ToolFailureKind.RUNTIME)
        return {"status": "success", "data": {"id": note_id, "title": str(note_title)[:_MAX_TITLE_LENGTH]}}

    @staticmethod
    def _error(message: str, kind: ToolFailureKind) -> ToolResult:
        return {
            "status": "error",
            "data": {"message": message, "error_type": kind.value, "retryable": False},
        }

    @staticmethod
    def format_result(result: ToolResult) -> str:
        return json.dumps(result, ensure_ascii=False, separators=(",", ":"))
