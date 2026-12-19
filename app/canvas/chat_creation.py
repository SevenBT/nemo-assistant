"""Create an independent Canvas document from a chat tool call."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from app.i18n import t
from app.runtime.cancellation import CancellationToken
from app.storage.canvas_store import CanvasDocumentStore, MAX_CANVAS_TITLE_LENGTH
from app.tools.base import BuiltinTool
from app.tools.schema import Str, tool_params

CREATE_CANVAS_FROM_CHAT = "create_canvas_from_chat"
MAX_DIAGRAM_SOURCE = 10_000
MAX_DIAGRAM_BRIEF = 2_000


@dataclass(frozen=True, slots=True)
class ConvertedCanvas:
    elements: list[dict]
    thumbnail: bytes | None = None


DiagramConverter = Callable[[str, str, CancellationToken | None], ConvertedCanvas]


class CreateCanvasFromChatTool(BuiltinTool):
    """Use the shared Drawnix converter and persist only a successful conversion."""

    def __init__(self, store: CanvasDocumentStore, convert: DiagramConverter):
        self._store = store
        self._convert = convert

    @property
    def name(self) -> str:
        return CREATE_CANVAS_FROM_CHAT

    @property
    def description(self) -> str:
        return t("canvas.chat.toolDescription")

    @property
    def parameters(self) -> dict[str, Any]:
        return tool_params(
            "title", "kind", "source",
            title={"type": "string", "maxLength": MAX_CANVAS_TITLE_LENGTH},
            kind=Str(enum=["mindmap", "flowchart"]),
            source={
                "type": "string",
                "description": t("canvas.chat.source"),
                "maxLength": MAX_DIAGRAM_SOURCE,
            },
            brief={
                "type": "string",
                "description": t("canvas.chat.brief"),
                "maxLength": MAX_DIAGRAM_BRIEF,
            },
        )

    def execute(self, params: dict[str, Any]) -> dict[str, Any]:
        return self.execute_with_cancellation(params, None)

    def execute_with_cancellation(
        self, params: dict[str, Any], cancel_token: CancellationToken | None,
    ) -> dict[str, Any]:
        title = params["title"].strip()
        source = params["source"].strip()
        brief = params.get("brief", "").strip()
        if (
            not title or len(title) > MAX_CANVAS_TITLE_LENGTH
            or not source or len(source) > MAX_DIAGRAM_SOURCE
            or len(brief) > MAX_DIAGRAM_BRIEF
        ):
            return _failure(t("canvas.chat.invalidDefinition"), "param_invalid")
        if cancel_token is not None and cancel_token.is_cancelled():
            return _failure(t("canvas.chat.cancelled"))
        try:
            converted = self._convert(params["kind"], source, cancel_token)
        except TimeoutError:
            return _failure(t("canvas.chat.timeout"), "timeout")
        except (ValueError, RuntimeError) as exc:
            return _failure(str(exc))
        if cancel_token is not None and cancel_token.is_cancelled():
            return _failure(t("canvas.chat.cancelled"))
        conversation = [{"role": "user", "content": brief}] if brief else []
        document = self._store.create(title, elements=converted.elements, conversation=conversation)
        if converted.thumbnail is not None:
            self._store.save_thumbnail(document.document_id, converted.thumbnail)
        return {
            "status": "success",
            "data": {"document_id": document.document_id, "title": document.title},
        }


def _failure(message: str, error_type: str = "runtime") -> dict:
    return {
        "status": "error",
        "data": {"message": message, "error_type": error_type, "retryable": False},
    }
