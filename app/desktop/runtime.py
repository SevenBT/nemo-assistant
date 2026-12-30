"""Composition root for the desktop application's services."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from app.config.config import cfg
from app.conversation.consolidator import Consolidator
from app.conversation.dream import Dream
from app.desktop.agent_factory import create_agent_worker
from app.desktop.canvas_runtime import CanvasFeatureRuntime
from app.desktop.notes_runtime import NotesFeatureRuntime
from app.desktop.screenshot_runtime import ScreenshotFeatureRuntime
from app.desktop.scheduler import SchedulerManager
from app.llm.llm_gateway import LLMGateway
from app.observability.trace_store import TraceStore
from app.storage.canvas_store import CanvasDocumentStore
from app.storage.memory_manager import MemoryManager
from app.storage.note_manager import NoteManager
from app.storage.session_manager import SessionManager
from app.tools.context import ToolContext, ToolEvents
from app.tools.loader import load_builtin_tools
from app.tools.registry import DEFAULT_OFF_TOOLS, ToolRegistry


class DesktopRuntime:
    """Own shared desktop services and their application lifecycle."""

    def __init__(
        self,
        *,
        session_mgr: SessionManager,
        scheduler: SchedulerManager,
        note_mgr: NoteManager,
        trace_store: TraceStore | None = None,
        llm_gateway: LLMGateway | None = None,
        registry: ToolRegistry | None = None,
        memory_mgr: MemoryManager | None = None,
        consolidator: Consolidator | None = None,
        dream: Dream | None = None,
        canvas_store: CanvasDocumentStore | None = None,
    ):
        self.sessions = session_mgr
        self.scheduler = scheduler
        self.notes = note_mgr
        self.notes_feature = NotesFeatureRuntime(self.notes, self.scheduler)
        self.screenshot_feature = ScreenshotFeatureRuntime()
        self.trace_store = trace_store or TraceStore()
        self.trace_store.prune()
        self.llm_gateway = llm_gateway or LLMGateway(trace_sink=self.trace_store)
        self.registry = registry or ToolRegistry()
        self.memory = memory_mgr or MemoryManager(self.notes.db)
        model = cfg.get(cfg.litellmDefaultModel) or "default"
        self.consolidator = consolidator or Consolidator(
            llm_gateway=self.llm_gateway,
            memory_mgr=self.memory,
            model=model,
        )
        self.dream = dream or Dream(
            llm_gateway=self.llm_gateway,
            memory_mgr=self.memory,
        )
        self.canvas_store = canvas_store or CanvasDocumentStore()
        self.canvas_feature = CanvasFeatureRuntime(self.canvas_store)
        self.agent_worker_factory = create_agent_worker
        self._closed = False
        self._tools_initialized = False

    @classmethod
    def create(cls) -> "DesktopRuntime":
        """Create the standard runtime for the desktop entry point."""
        return cls(
            session_mgr=SessionManager(),
            scheduler=SchedulerManager(),
            note_mgr=NoteManager(),
        )

    def initialize_tools(
        self,
        *,
        confirm_action: Callable[[str, str], bool],
        note_created: Callable[[], None],
        scheduler_result: Callable[[str, str, dict], None],
        canvas_conversion: Callable,
    ) -> None:
        """Load tools and connect scheduler callbacks once the UI is ready."""
        if self._tools_initialized:
            return

        workspace_value = cfg.get(cfg.toolWorkspace)
        workspace = Path(workspace_value) if workspace_value else Path.home() / "Documents"
        context = ToolContext(
            config=cfg,
            workspace=workspace,
            note_mgr=self.notes,
            scheduler=self.scheduler,
            llm_gateway=self.llm_gateway,
            events=ToolEvents(note_created=note_created),
            confirm_action=confirm_action,
            exec_mode=cfg.get(cfg.execMode),
            exec_require_confirmation=cfg.get(cfg.execRequireConfirmation),
            extra={"memory_mgr": self.memory},
        )
        load_builtin_tools(context, self.registry)

        from app.canvas.chat_creation import CreateCanvasFromChatTool

        self.registry.register(CreateCanvasFromChatTool(
            self.canvas_store, canvas_conversion,
        ))

        states = cfg.get(cfg.toolStates)
        if not cfg.get(cfg.toolDefaultsSeeded):
            states = self.registry.seed_default_off(DEFAULT_OFF_TOOLS, states)
            cfg.set(cfg.toolStates, states)
            cfg.set(cfg.toolDefaultsSeeded, True)
        self.registry.apply_saved_states(states)
        self.scheduler.set_tool_manager(self.registry)
        self.scheduler.set_result_callback(scheduler_result)
        self._tools_initialized = True

    def start(self) -> None:
        """Start scheduled work after all tool callbacks are connected."""
        self.scheduler.start()

    def close(self) -> None:
        """Close shared services exactly once."""
        if self._closed:
            return
        self._closed = True
        self.scheduler.stop()
        self.llm_gateway.close()
