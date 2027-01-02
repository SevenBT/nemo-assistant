"""Chat session and AgentThread UI controller."""

import logging
import threading
from functools import partial

from PyQt6.QtCore import QObject, pyqtSignal

from app.adapters.agent.tools import CHAT_CORE_TOOLS, CHAT_TOOL_GROUPS, ScopedRegistryToolRuntime
from app.config.config import cfg
from app.desktop.agent_thread import AgentThread
from app.i18n import t, all_translations
from app.models.message import Message, MessageRole, ToolCall
from app.models.session import (
    default_session_title,
    is_default_session_title,
    SOURCE_MANUAL,
    SOURCE_READING,
)
from app.ui.manual_params_dialog import ManualParamsDialog
from app.ui.session_settings_dialog import SessionSettingsDialog

logger = logging.getLogger(__name__)


def _cancelled_marker() -> str:
    """「已取消」标记（按当前语言）。"""
    return t("chat.cancelled")


def reading_session_title() -> str:
    """划词「连续解释」快速会话的默认标题（按当前语言）。"""
    return t("session.reading.defaultTitle")


def is_reading_session_title(title: str) -> bool:
    """是否仍是快速会话默认标题——兼容任何语言写入的旧数据。"""
    return title in all_translations("session.reading.defaultTitle")


class ChatSessionController(QObject):
    """Coordinates session list state, chat widgets, and background agent workers."""

    chat_view_requested = pyqtSignal()
    _session_load_finished = pyqtSignal(str, int, object, int)

    def __init__(
        self,
        *,
        parent,
        session_mgr,
        llm_gateway,
        registry,
        prompt_builder,
        chat,
        input_widget,
        session_panel,
        tool_status,
        consolidator=None,
        trace_store=None,
        agent_worker_factory=None,
    ):
        super().__init__(parent)
        self._parent = parent
        self._sessions = session_mgr
        self._llm = llm_gateway
        self._registry = registry
        self._prompt_builder = prompt_builder
        self._chat = chat
        self._input = input_widget
        self._session_panel = session_panel
        self._tool_status = tool_status
        self._consolidator = consolidator
        self._trace_store = trace_store
        if agent_worker_factory is None:
            from app.desktop.agent_factory import create_agent_worker

            agent_worker_factory = create_agent_worker
        self._agent_worker_factory = agent_worker_factory

        self._current_session_id: str | None = None
        self._workers: dict[str, AgentThread] = {}
        self._cancelling_sessions: set[str] = set()
        self._session_live: dict[str, dict] = {}
        # 待生效编辑：{sid: user message id}。普通发送永不截断历史；只有
        # submit_edit() 再次确认目标仍是最后一条 user 消息后才执行替换。
        self._pending_edit: dict[str, str] = {}
        self._current_ai_bubble = None
        self._current_ai_msg: Message | None = None
        self._current_ai_text = ""
        self._loading_session_id: str | None = None
        self._session_switch_generation = 0
        # (session id, switch generation, data version) while a cold session loads.
        self._pending_session_load: tuple[str, int, int] | None = None
        self._switching_previous_id: str | None = None
        self._settings_session_id: str | None = None
        self._cleaned_up = False
        self._session_load_finished.connect(self._on_session_load_finished)

    @property
    def current_session_id(self) -> str | None:
        return self._current_session_id

    def bind_targets(self, *, chat, input_widget, tool_status):
        """Swap the render targets (chat view / input / tool status).

        Used when toggling between normal and mini display modes: the same
        controller (and its live workers) keeps driving whichever widget set
        is currently visible. Call switch_session() afterwards to rebuild the
        newly-bound chat view and restore any in-flight streaming state.
        """
        self._chat = chat
        self._input = input_widget
        self._tool_status = tool_status

    # ── 会话摘要与按需加载 ──────────────────────────────────────────────

    def _supports_lazy_sessions(self) -> bool:
        return hasattr(self._sessions, "get_session_summaries") and hasattr(
            self._sessions, "load_session_with_version"
        )

    def _list_sessions(self):
        if hasattr(self._sessions, "get_session_summaries"):
            return self._sessions.get_session_summaries()
        return self._sessions.get_sessions()

    def _get_summary(self, sid: str):
        if hasattr(self._sessions, "get_summary"):
            return self._sessions.get_summary(sid)
        return self._sessions.get(sid)

    def _session_exists(self, sid: str) -> bool:
        if hasattr(self._sessions, "has_summary"):
            return self._sessions.has_summary(sid)
        return self._sessions.get(sid) is not None

    def _loaded_session(self, sid: str | None):
        if not sid:
            return None
        if hasattr(self._sessions, "get_loaded"):
            return self._sessions.get_loaded(sid)
        return self._sessions.get(sid)

    def _require_session(self, sid: str):
        if hasattr(self._sessions, "get_loaded"):
            session = self._sessions.get_loaded(sid)
            if session is not None:
                return session
        return self._sessions.get(sid)

    def _current_session_loading(self) -> bool:
        pending = self._pending_session_load
        return bool(
            pending is not None
            and pending[0] == self._current_session_id
            and pending[1] == self._session_switch_generation
        )

    def _update_session_protection(self) -> None:
        setter = getattr(self._sessions, "set_protected_sessions", None)
        if setter is None:
            return
        protected: set[str] = set()
        if self._current_session_id:
            protected.add(self._current_session_id)
        protected.update(self._workers.keys())
        protected.update(self._cancelling_sessions)
        protected.update(self._pending_edit.keys())
        protected.update(self._session_live.keys())
        if self._settings_session_id:
            protected.add(self._settings_session_id)
        if self._pending_session_load:
            protected.add(self._pending_session_load[0])
        if self._switching_previous_id:
            protected.add(self._switching_previous_id)
        setter(protected)

    def _apply_live_state(self, sid: str) -> None:
        live = self._session_live.get(sid)
        if live:
            if sid in self._cancelling_sessions:
                self._input.set_cancelling(True)
            else:
                self._input.set_running(True)
                if not live.get("first_chunk_sent"):
                    self._chat.start_typing()
        else:
            self._input.set_running(False)

    def _display_session(self, sid: str, session, switch_generation: int) -> None:
        self._pending_session_load = None
        self._switching_previous_id = None
        self._loading_session_id = sid
        self._chat.load_session(
            session.messages,
            on_complete=partial(
                self._restore_loaded_session, sid, switch_generation
            ),
        )
        self._apply_live_state(sid)
        self._update_session_protection()
        self._input.focus()

    def _start_background_session_load(self, sid: str, switch_generation: int) -> None:
        expected_version = self._sessions.data_version(sid)
        self._pending_session_load = (sid, switch_generation, expected_version)
        self._loading_session_id = sid
        if hasattr(self._chat, "begin_session_loading"):
            self._chat.begin_session_loading()
        self._update_session_protection()

        def worker() -> None:
            try:
                result = self._sessions.load_session_with_version(sid)
            except Exception:
                logger.exception("[ChatSessionController] Could not load session %s", sid)
                result = None
            if result is None:
                session, version = None, -1
            else:
                session, version = result
            try:
                self._session_load_finished.emit(sid, switch_generation, session, version)
            except RuntimeError:
                pass

        threading.Thread(
            target=worker, name="nemo-session-load", daemon=True,
        ).start()

    def _on_session_load_finished(
        self, sid: str, switch_generation: int, session, version: int,
    ) -> None:
        if self._cleaned_up:
            return
        pending = self._pending_session_load
        if pending is None or pending[0] != sid or pending[1] != switch_generation:
            return
        if sid != self._current_session_id or switch_generation != self._session_switch_generation:
            return
        if session is None or not self._session_exists(sid):
            self._recover_failed_session_load(sid)
            return
        current_version = self._sessions.data_version(sid)
        if version != current_version:
            # A newer write landed while the record was reading. Retry against
            # the current data version instead of displaying stale content.
            self._start_background_session_load(sid, switch_generation)
            return
        self._display_session(sid, session, switch_generation)

    def _recover_failed_session_load(self, sid: str) -> None:
        self._pending_session_load = None
        self._loading_session_id = None
        previous = self._switching_previous_id
        self._switching_previous_id = None
        target = None
        if previous and previous != sid and self._session_exists(previous):
            target = previous
        if target is None:
            candidates = [s for s in self._list_sessions() if s.id != sid]
            if candidates:
                target = candidates[0].id
        if target is None:
            self._update_session_protection()
            return
        self._session_panel.select(target)
        self.switch_session(target, _recovering=True)

    def init_sessions(self):
        sessions = list(self._list_sessions())
        if not sessions:
            self._sessions.create()
            sessions = list(self._list_sessions())
        self._session_panel.load(sessions, sessions[0].id)
        self.switch_session(sessions[0].id)
        # 恢复激活的阅读会话标记（●）；指向的会话已不存在则清空。
        active_id = cfg.get(cfg.activeReadingSessionId) or ""
        if active_id and not self._session_exists(active_id):
            active_id = ""
            cfg.set(cfg.activeReadingSessionId, "")
        self._session_panel.set_active_reading(active_id)

    def new_session(self, source: str = SOURCE_MANUAL):
        """新建会话并切过去。

        source=SOURCE_READING（在「快速会话」tab 点 +）时建为快速会话并
        自动激活（●），让随后的划词连续解释接续到这个带主题铺垫的会话。

        若当前 tab 下已存在一个空白会话（无消息、默认标题），则直接切过去，
        不再重复新建——避免点 + 攒出一堆空会话。
        """
        existing = self._find_blank_session(source)
        if existing is not None:
            sessions = list(self._list_sessions())
            self._session_panel.load(sessions, existing.id)
            self.switch_session(existing.id)
            if source == SOURCE_READING:
                self.set_active_reading(existing.id)
            return

        if source == SOURCE_READING:
            session = self._sessions.create(
                title=reading_session_title(), source=SOURCE_READING
            )
        else:
            session = self._sessions.create()
        sessions = list(self._list_sessions())
        self._session_panel.load(sessions, session.id)
        self.switch_session(session.id)
        if source == SOURCE_READING:
            self.set_active_reading(session.id)

    def _find_blank_session(self, source: str):
        """返回该来源下首个空白会话（无消息且仍是默认标题），没有则 None。

        reading 来源用快速会话默认标题，manual 用普通默认标题；标题被改过
        或已有消息都视为非空白，不复用。默认标题判断兼容任何语言写入的旧数据。
        """
        is_default = (
            is_reading_session_title if source == SOURCE_READING
            else is_default_session_title
        )
        for summary in self._list_sessions():
            if summary.source != source:
                continue
            if not is_default(summary.title):
                continue
            session = self._loaded_session(summary.id) or self._require_session(summary.id)
            if session is not None and not session.messages and is_default(session.title):
                return session
        return None

    def start_vision_session(self, attachments: list, vision_action):
        """识图：为每次截图动作新建一个会话并切过去，附上图片。

        所有识图动作（解释/翻译/解题/转表格/问AI）都会将图片添加到附件预览、
        填充预设提示词（若有）、光标聚焦到输入框,等待用户点击发送按钮。
        用户可以在发送前修改提示词或追加额外问题。
        """
        self.chat_view_requested.emit()
        session = self._sessions.create(title=vision_action.session_title)

        sessions = list(self._list_sessions())
        self._session_panel.load(sessions, session.id)
        self.switch_session(session.id)

        self._input.add_pending_attachments(attachments)

        if vision_action.auto_send:
            self.submit(vision_action.prompt)
        else:
            self._input.set_text(vision_action.prompt)
            self._input.focus()

    def start_text_session(self, text: str, text_action, *, prefill_reply: str = ""):
        """划词：为一段选中文字新建会话并切过去，按动作处理。

        与识图（start_vision_session）平行：那边挂图片附件，这边把选中文字
        填入 prompt。解释/翻译等动作直接发出去，结果显示在浮窗聊天区。
        「存笔记」等无 prompt 的本地动作不应走到这里，由调用方按 key 分发。

        - prefill_reply 为空：直接发出查询，等 LLM 回复。
        - prefill_reply 非空：注入气泡里已得到的问答，不重复请求 LLM。
        """
        self.chat_view_requested.emit()
        session = self._sessions.create(title=text_action.session_title)
        sessions = list(self._list_sessions())
        self._session_panel.load(sessions, session.id)
        self.switch_session(session.id)

        if prefill_reply:
            self.inject_exchange(text_action.render(text), prefill_reply)
        else:
            self.submit(text_action.render(text))

    def inject_exchange(self, user_text: str, assistant_text: str):
        """注入一对已完成的问答到当前会话（不触发 LLM）。

        用于气泡「在小窗继续」：把气泡里已经得到的问答原样搬进小窗会话，
        用户可直接追问，无需重复请求 LLM。
        """
        sid = self._current_session_id
        if not sid or self._current_session_loading():
            return

        user_msg = Message(role=MessageRole.USER, content=user_text)
        self._sessions.add_message(sid, user_msg)
        self._chat.add_message(user_msg)

        ai_msg = Message(role=MessageRole.ASSISTANT, content=assistant_text)
        self._sessions.add_message(sid, ai_msg)
        self._chat.add_message(ai_msg)

        summary = self._get_summary(sid)
        if summary is not None:
            self._session_panel.update_title(sid, summary.title)
        self._input.focus()

    def forget_session_usage(self, sid: str):
        """Drop bounded usage calibration when a session is deleted."""
        forget = getattr(self._consolidator, "forget_usage", None)
        if callable(forget):
            forget(sid)

    def delete_session(self, sid: str):
        """删除会话 = 归档（软删除）：移出列表但保留数据，可在设置中恢复。"""
        self.forget_session_usage(sid)
        deleted = self._get_summary(sid)
        deleted_source = getattr(deleted, "source", None)

        # 删掉的若是激活中的阅读会话，清空激活指针。
        if cfg.get(cfg.activeReadingSessionId) == sid:
            self.set_active_reading("")

        self._sessions.archive(sid)
        sessions = list(self._list_sessions())
        if not sessions:
            self._sessions.create()
            sessions = list(self._list_sessions())

        # 优先选与被删会话同来源的会话，避免删除后跳到另一个 Tab
        target = next(
            (s for s in sessions if s.source == deleted_source),
            sessions[0],
        )
        self._session_panel.load(sessions, target.id)
        self.switch_session(target.id)

    def refresh_panel(self):
        """重载会话列表，保持当前选中。

        归档管理（恢复 / 彻底删除）在设置页操作后调用，让主窗列表同步。
        若当前会话恰好被彻底删除，则切到列表首个会话。
        """
        sessions = list(self._list_sessions())
        if not sessions:
            self._sessions.create()
            sessions = list(self._list_sessions())
        ids = {s.id for s in sessions}
        target = self._current_session_id if self._current_session_id in ids \
            else sessions[0].id
        self._session_panel.load(sessions, target)
        if target != self._current_session_id:
            self.switch_session(target)
        else:
            self._update_session_protection()

    def rename_session(self, sid: str, title: str):
        self._sessions.rename(sid, title)
        self._session_panel.update_title(sid, title)

    def open_session_settings(self, sid: str):
        session = self._require_session(sid)
        if not session:
            return

        self._settings_session_id = sid
        self._update_session_protection()
        try:
            dialog = SessionSettingsDialog(session, self._parent)
            if dialog.exec():
                self._sessions.update_system_prompt(sid, session.system_prompt)
                sessions = list(self._list_sessions())
                self._session_panel.load(sessions, sid)
        finally:
            self._settings_session_id = None
            self._update_session_protection()

    def pin_session(self, sid: str, pinned: bool):
        self._sessions.pin_session(sid, pinned)
        sessions = list(self._list_sessions())
        self._session_panel.load(sessions, sid)

    def reorder_sessions(self, ordered_ids: list):
        self._sessions.reorder_sessions(ordered_ids)
        self._update_session_protection()

    def select_session(self, sid: str):
        if sid != self._current_session_id:
            self.switch_session(sid)

    def cancel_worker(self, sid: str | None = None, *, mark_cancelled: bool = True):
        if sid is None:
            sid = self._current_session_id
        if not sid or sid in self._cancelling_sessions:
            return
        worker = self._workers.get(sid)
        live = self._session_live.get(sid)
        if worker is None:
            return

        self._cancelling_sessions.add(sid)
        self._update_session_protection()
        if mark_cancelled and live:
            self._mark_live_message_cancelled(sid, live)

        worker.cancel()
        if sid == self._current_session_id:
            self._chat.stop_typing()
            self._tool_status.hide()
            self._input.set_cancelling(True)

    def switch_session(self, sid: str, *, _recovering: bool = False):
        self._session_switch_generation += 1
        switch_generation = self._session_switch_generation
        # 切走即放弃未重发的编辑：待生效下标只对发起编辑时的那条消息有效。
        prev = self._current_session_id
        if prev is not None and prev != sid:
            if self._pending_edit.pop(prev, None) is not None:
                self._input.end_edit(clear=True)
            if not _recovering and self._session_exists(prev):
                self._switching_previous_id = prev
            else:
                self._switching_previous_id = None
        self._current_ai_bubble = None
        self._current_ai_msg = None
        self._current_ai_text = ""
        self._current_session_id = sid
        self._pending_session_load = None
        self._loading_session_id = None
        self._tool_status.hide()
        self._chat.stop_typing()

        session = self._loaded_session(sid)
        if session is not None:
            self._switching_previous_id = None
            self._loading_session_id = sid
            self._chat.load_session(
                session.messages,
                on_complete=partial(
                    self._restore_loaded_session, sid, switch_generation
                ),
            )
            self._update_session_protection()
        elif self._session_exists(sid):
            self._start_background_session_load(sid, switch_generation)
        else:
            self._switching_previous_id = None
            self._restore_loaded_session(sid, switch_generation)
            self._update_session_protection()

        self._apply_live_state(sid)
        self._input.focus()

    def _restore_loaded_session(self, sid: str, switch_generation: int) -> None:
        """Restore the live response target after the session view is rebuilt."""
        if (
            sid != self._current_session_id
            or switch_generation != self._session_switch_generation
        ):
            return
        self._loading_session_id = None
        live = self._session_live.get(sid)
        if live is None:
            return
        self._current_ai_msg = live["ai_msg"]
        self._current_ai_text = live["ai_text"]
        last = self._chat.last_bubble()
        if last and not last.is_user:
            self._current_ai_bubble = last
            self._current_ai_bubble.bind_message(live["ai_msg"])
        else:
            self._current_ai_bubble = None

    def on_files_attached(self, attachments: list):
        # 附件统一交给输入框的待发预览条管理（单一来源）。
        self._input.add_pending_attachments(attachments)

    def submit(self, text: str):
        """Append a normal user turn; pending edit state is never consumed as edit."""
        sid = self._current_session_id
        if not sid or sid in self._workers or self._current_session_loading():
            return
        if self._pending_edit.pop(sid, None) is not None:
            self._input.end_edit(clear=False)
            self._update_session_protection()
        self._submit_turn(sid, text)

    def submit_edit(self, text: str) -> None:
        """Replace the last user turn only when the recorded message still matches."""
        sid = self._current_session_id
        if not sid or sid in self._workers or self._current_session_loading():
            return
        target_id = self._pending_edit.pop(sid, None)
        self._update_session_protection()
        session = self._loaded_session(sid) or self._require_session(sid)
        edit_idx = self._message_index(session.messages, target_id) if session else None
        last_user_idx = self._last_user_index(session.messages) if session else None
        if edit_idx is not None and edit_idx == last_user_idx:
            session.messages = session.messages[:edit_idx]
            self._chat.load_session(
                session.messages,
                on_complete=partial(self._submit_after_session_load, sid, text),
            )
            return
        self._submit_turn(sid, text)

    def _submit_after_session_load(self, sid: str, text: str) -> None:
        if sid == self._current_session_id:
            self._submit_turn(sid, text)

    def cancel_edit(self) -> None:
        sid = self._current_session_id
        if not sid:
            return
        self._pending_edit.pop(sid, None)
        self._update_session_protection()

    def _submit_turn(self, sid: str, text: str) -> None:
        attachments = self._input.take_pending_attachments()
        user_msg = Message(
            role=MessageRole.USER,
            content=text,
            attachments=attachments,
        )

        self._sessions.add_message(sid, user_msg)
        self._chat.add_message(user_msg)
        summary = self._get_summary(sid)
        if summary is not None:
            self._session_panel.update_title(sid, summary.title)

        ai_msg = Message(role=MessageRole.ASSISTANT, content="")
        self._sessions.add_message(sid, ai_msg)

        self._session_live[sid] = {
            "ai_msg": ai_msg,
            "ai_text": "",
            "first_chunk_sent": False,
        }
        self._current_ai_msg = ai_msg
        self._current_ai_bubble = None
        self._current_ai_text = ""

        self._begin_turn(sid)

    def _begin_turn(self, sid: str):
        """启动一轮 AgentThread：装配 live 状态、起 worker。

        submit() 与 regenerate_last() 共用：两者都在会话尾部已有一条空的
        assistant 占位消息、并设好 live 状态后调用此方法，避免重复的
        worker 装配逻辑。

        对话压缩由工厂注入的 RequestPreparer 按请求执行，不再在此直接调用
        consolidator。
        """
        self._input.set_running(True)
        self._tool_status.hide()
        self._chat.start_typing()

        session = self._require_session(sid)
        if session is None:
            return

        api_msgs = self._prompt_builder.build(session.messages[:-1], sid, include_tool_instructions=False)
        tools = ScopedRegistryToolRuntime(
            self._registry,
            initial_tool_ids=CHAT_CORE_TOOLS,
            loadable_groups=CHAT_TOOL_GROUPS,
            loaded_tool_ids=tuple(session.loaded_tool_ids),
            retain_loaded_tools=partial(self._sessions.remember_loaded_tools, sid),
        )

        worker = self._agent_worker_factory(
            llm_gateway=self._llm,
            registry=self._registry,
            api_messages=api_msgs,
            session_id=sid,
            trace_store=self._trace_store,
            consolidator=self._consolidator,
            scoped_tools=tools,
        )
        self._workers[sid] = worker
        self._update_session_protection()
        self._connect_worker(sid, worker)
        worker.start()

    # ── 消息级操作：复制 / 重新生成 / 编辑重发（仅作用于最后一轮）─────────────
    def copy_reply(self, message: Message):
        """把某条消息的原始文本复制到剪贴板。

        复制成功的反馈由气泡按钮自身切换成对号图标呈现（见 MessageBubble），
        这里不再弹通知。
        """
        from PyQt6.QtWidgets import QApplication

        text = message.content or ""
        if not text:
            return
        QApplication.clipboard().setText(text)

    def regenerate_last(self, _message: Message | None = None):
        """重新生成最后一轮 AI 回复：截断到最后一条用户消息之后，重跑。"""
        sid = self._current_session_id
        if not sid or sid in self._workers or self._current_session_loading():
            return
        session = self._loaded_session(sid) or self._require_session(sid)
        if session is None:
            return
        # 找到最后一条用户消息的位置，丢弃其后的所有 assistant/tool 消息。
        last_user_idx = self._last_user_index(session.messages)
        if last_user_idx is None:
            return
        session.messages = session.messages[: last_user_idx + 1]

        ai_msg = Message(role=MessageRole.ASSISTANT, content="")
        self._sessions.add_message(sid, ai_msg)
        self._session_live[sid] = {
            "ai_msg": ai_msg,
            "ai_text": "",
            "first_chunk_sent": False,
        }
        self._current_ai_msg = ai_msg
        self._current_ai_bubble = None
        self._current_ai_text = ""
        self._chat.load_session(
            session.messages[:-1],
            on_complete=partial(self._begin_turn_after_session_load, sid),
        )

    def _begin_turn_after_session_load(self, sid: str) -> None:
        if sid == self._current_session_id:
            self._begin_turn(sid)

    def edit_last(self, message: Message):
        """Enter explicit edit mode for the current session's last user message."""
        sid = self._current_session_id
        if not sid or sid in self._workers or self._current_session_loading():
            return
        session = self._loaded_session(sid) or self._require_session(sid)
        if session is None:
            return
        last_user_idx = self._last_user_index(session.messages)
        if last_user_idx is None:
            return
        user_msg = session.messages[last_user_idx]
        if user_msg.id != message.id:
            return
        self._pending_edit[sid] = user_msg.id
        self._update_session_protection()
        self._input.begin_edit(
            user_msg.content or "", list(user_msg.attachments)
        )
        self._input.focus()

    @staticmethod
    def _message_index(
        messages: list[Message], message_id: str | None
    ) -> int | None:
        if message_id is None:
            return None
        for i, message in enumerate(messages):
            if message.id == message_id:
                return i
        return None

    @staticmethod
    def _last_user_index(messages: list[Message]) -> int | None:
        """返回最后一条 user 消息的下标，没有则 None。"""
        for i in range(len(messages) - 1, -1, -1):
            if messages[i].role == MessageRole.USER:
                return i
        return None

    # ── 划词「续入/新建会话」：填入快速会话输入框，等用户手动发 ──────────────
    def compose_in_reading(self, text: str, *, force_new: bool) -> str:
        """续入/新建：切到（激活或新建的）快速会话，把选中文填进输入框。

        不预设提示词、不自动发送——用户在输入框补充指令后自己点发送，走正常
        submit。force_new=True 或无激活会话时新建并激活快速会话，否则接续激活会话。

        返回归入的快速会话 id。
        """
        self.chat_view_requested.emit()
        sid = self._resolve_reading_session(force_new)
        self._session_panel.load(self._list_sessions(), sid)
        self.switch_session(sid)
        # 把选中文原样填进输入框，光标置末尾、聚焦，等用户补指令。
        self._input.set_text(text)
        return sid

    def _resolve_reading_session(self, force_new: bool) -> str:
        """返回续入/新建要写入的快速会话 id：接续激活会话或新建并激活。"""
        if not force_new:
            active_id = cfg.get(cfg.activeReadingSessionId) or ""
            if active_id and self._session_exists(active_id):
                return active_id
        session = self._sessions.create(
            title=reading_session_title(), source=SOURCE_READING
        )
        self.set_active_reading(session.id)
        return session.id

    def set_active_reading(self, sid: str):
        """设为当前激活的快速会话（至多一个）；刷新列表的激活标记。"""
        cfg.set(cfg.activeReadingSessionId, sid)
        self._session_panel.set_active_reading(sid)

    def cleanup(self):
        self._cleaned_up = True
        self._pending_session_load = None
        self._switching_previous_id = None
        for sid in list(self._workers):
            self.cancel_worker(sid, mark_cancelled=False)
        self._update_session_protection()

    def _connect_worker(self, sid: str, worker: AgentThread):
        worker.text_chunk.connect(
            lambda delta, s=sid, w=worker: self._on_text_chunk(s, delta, w)
        )
        worker.tool_event.connect(
            lambda call_id, phase, payload, s=sid, w=worker: self._on_tool_event(
                s, call_id, phase, payload, w
            )
        )
        worker.need_input.connect(
            lambda call_id, tool_name, params, s=sid, w=worker: self._on_need_input(
                s, call_id, tool_name, params, w
            )
        )
        worker.new_turn.connect(
            lambda turn_count, s=sid, w=worker: self._on_new_turn(s, turn_count, w)
        )
        worker.done.connect(
            lambda info, s=sid, w=worker: self._on_done(s, info, w)
        )
        worker.finished.connect(
            lambda s=sid, w=worker: self._on_worker_finished(s, w)
        )

    def _is_current_worker(self, sid: str, worker: AgentThread | None) -> bool:
        return worker is None or self._workers.get(sid) is worker

    def _on_text_chunk(
        self, sid: str, delta: str, worker: AgentThread | None = None
    ):
        if not self._is_current_worker(sid, worker) or sid in self._cancelling_sessions:
            return
        live = self._session_live.get(sid)
        if live is None:
            return
        live["ai_text"] += delta
        if live["ai_msg"]:
            live["ai_msg"].content = live["ai_text"]
        if sid != self._current_session_id:
            return
        if not live.get("first_chunk_sent"):
            self._chat.stop_typing()
            live["first_chunk_sent"] = True
        self._current_ai_text = live["ai_text"]
        if self._loading_session_id == sid:
            return
        if self._current_ai_bubble is None and self._current_ai_msg:
            self._current_ai_bubble = self._chat.add_message(self._current_ai_msg)
        try:
            if self._current_ai_bubble:
                # 流式路径走去抖渲染，合并窗口内的多个 token 只重渲染一次。
                self._current_ai_bubble.set_content_streaming(self._current_ai_text)
        except RuntimeError:
            self._current_ai_bubble = None

    def _on_tool_event(
        self,
        sid: str,
        call_id: str,
        phase: str,
        payload: dict,
        worker: AgentThread | None = None,
    ):
        if not self._is_current_worker(sid, worker):
            return
        session = self._loaded_session(sid) or self._require_session(sid)
        live = self._session_live.get(sid)
        is_cancelling = sid in self._cancelling_sessions
        if phase == "message":
            if live and live.get("ai_msg"):
                live["ai_msg"].provider_state = payload.get("provider_state") or {}
                live["ai_msg"].reasoning_content = payload.get("reasoning_content")
                live["provider_calls"] = {tc["id"]: tc.get("extra_content", {})
                                          for tc in payload.get("tool_calls", [])}
                self._sessions.save_session(sid)
            return
        if phase == "start":
            tool_name = payload["name"]
            params = payload["params"]
            if live and live.get("ai_msg"):
                tool_call = ToolCall(
                    id=call_id,
                    name=tool_name,
                    arguments=params,
                    status="running",
                    extra_content=live.get("provider_calls", {}).get(call_id, {}),
                )
                live["ai_msg"].tool_calls.append(tool_call)
                if is_cancelling:
                    self._sessions.save_session(sid)
            if (
                is_cancelling
                or sid != self._current_session_id
                or self._loading_session_id == sid
            ):
                return
            # 工具执行期间保持亮条转动——执行本身就是「任务进行中」，
            # 不要 stop_typing，否则长耗时工具（如 websearch）期间界面没有
            # 任何动画反馈，看起来像卡死/失败。
            self._chat.start_typing()
            if self._current_ai_bubble is None and self._current_ai_msg:
                self._current_ai_bubble = self._chat.add_message(self._current_ai_msg)
            if self._current_ai_bubble:
                self._current_ai_bubble.clear_text()
                self._current_ai_bubble.add_tool_card(call_id, tool_name, params)
            self._chat.scroll_bottom()
        elif phase == "done":
            result = payload["result"]
            if session:
                for message in reversed(session.messages):
                    for tool_call in message.tool_calls:
                        if tool_call.id == call_id:
                            tool_call.result = result
                            tool_call.status = result.get("status", "success")
                            self._sessions.save_session(sid)
                            break
            if sid != self._current_session_id:
                return
            if self._current_ai_bubble:
                self._current_ai_bubble.update_tool_card(call_id, result)

    def _on_need_input(
        self,
        sid: str,
        call_id: str,
        tool_name: str,
        param_names: list,
        source_worker: AgentThread | None = None,
    ):
        worker = self._workers.get(sid)
        if (
            worker is None
            or (source_worker is not None and worker is not source_worker)
            or sid in self._cancelling_sessions
        ):
            return
        if sid == self._current_session_id:
            dialog = ManualParamsDialog(tool_name, param_names, self._parent)
            params = dialog.get_values() if dialog.exec() else {}
        else:
            params = {}
        worker.supply_input(params)

    def _on_new_turn(
        self, sid: str, turn_count: int, worker: AgentThread | None = None
    ):
        if not self._is_current_worker(sid, worker) or sid in self._cancelling_sessions:
            return
        ai_msg = Message(role=MessageRole.ASSISTANT, content="")
        self._sessions.add_message(sid, ai_msg)
        live = self._session_live.get(sid)
        if live:
            live["ai_msg"] = ai_msg
            live["ai_text"] = ""
            live["first_chunk_sent"] = False
        if sid != self._current_session_id:
            return
        self._current_ai_msg = ai_msg
        self._current_ai_text = ""
        if self._current_ai_bubble:
            self._current_ai_bubble.bind_message(ai_msg)
            self._current_ai_bubble.clear_text()
        self._chat.start_typing()

    def _on_done(
        self, sid: str, info: dict, worker: AgentThread | None = None
    ):
        if not self._is_current_worker(sid, worker):
            return
        if sid in self._cancelling_sessions:
            return
        live = self._session_live.get(sid)
        ok = info.get("ok", True)
        error_msg = info.get("error")

        if ok:
            if live and live["ai_msg"] and not live["ai_msg"].content:
                live["ai_msg"].content = live["ai_text"]
                if (
                    live["ai_text"]
                    and sid == self._current_session_id
                    and self._current_ai_bubble is None
                ):
                    self._current_ai_bubble = self._chat.add_message(live["ai_msg"])
            # 终态强制立即渲染：把去抖窗口里可能还没落地的最后一段文本刷出来，
            # 否则 done 紧跟最后一个 chunk 到达时，尾部内容会停留在上一帧。
            if sid == self._current_session_id and self._current_ai_bubble:
                try:
                    self._current_ai_bubble.set_content(self._current_ai_text)
                except RuntimeError:
                    self._current_ai_bubble = None
            session = self._loaded_session(sid) or self._require_session(sid)
            if session:
                session.messages = [
                    message
                    for message in session.messages
                    if not (
                        message.role == MessageRole.ASSISTANT
                        and not message.content
                        and not message.tool_calls
                    )
                ]
        else:
            error_text = self._format_error(error_msg)
            if live and live["ai_msg"]:
                live["ai_msg"].content = error_text
            if sid == self._current_session_id:
                if self._current_ai_bubble is None and self._current_ai_msg:
                    self._current_ai_bubble = self._chat.add_message(
                        self._current_ai_msg
                    )
                if self._current_ai_bubble:
                    try:
                        self._current_ai_bubble.set_content(error_text)
                    except RuntimeError:
                        pass

        self._sessions.save_session(sid)
        self._workers.pop(sid, None)
        self._session_live.pop(sid, None)
        self._update_session_protection()
        if sid != self._current_session_id:
            return
        self._chat.stop_typing()
        self._tool_status.hide()
        self._input.set_running(False)
        self._input.focus()
        self._current_ai_msg = None
        self._current_ai_bubble = None

    def _mark_live_message_cancelled(self, sid: str, live: dict):
        ai_msg = live.get("ai_msg")
        if ai_msg is None:
            return
        text = live.get("ai_text") or ai_msg.content or ""
        ai_msg.content = self._cancelled_content(text)
        self._sessions.save_session(sid)
        if sid != self._current_session_id:
            return
        if self._current_ai_bubble is None:
            self._current_ai_msg = ai_msg
            self._current_ai_bubble = self._chat.add_message(ai_msg)
        if self._current_ai_bubble:
            try:
                self._current_ai_bubble.set_content(ai_msg.content)
            except RuntimeError:
                self._current_ai_bubble = None
        self._chat.scroll_bottom()

    def _cancelled_content(self, text: str) -> str:
        text = text.rstrip()
        marker = _cancelled_marker()
        if text.endswith(marker):
            return text
        if text:
            return f"{text}\n\n{marker}"
        return marker

    def _on_worker_finished(self, sid: str, worker: AgentThread) -> None:
        if self._workers.get(sid) is not worker:
            return
        if sid not in self._cancelling_sessions:
            return
        live = self._session_live.get(sid)
        if live:
            self._finalize_cancelled_tools(sid, live)
        self._sessions.save_session(sid)
        self._workers.pop(sid, None)
        self._session_live.pop(sid, None)
        self._cancelling_sessions.discard(sid)
        self._update_session_protection()
        if sid != self._current_session_id:
            return
        self._chat.stop_typing()
        self._tool_status.hide()
        self._input.set_cancelling(False)
        self._input.set_running(False)
        self._input.focus()
        self._current_ai_msg = None
        self._current_ai_bubble = None

    def _finalize_cancelled_tools(self, sid: str, live: dict) -> None:
        ai_msg = live.get("ai_msg")
        if ai_msg is None:
            return
        result = {
            "status": "error",
            "data": {"message": _cancelled_marker()},
        }
        for tool_call in ai_msg.tool_calls:
            if tool_call.status not in ("pending", "running"):
                continue
            tool_call.result = dict(result)
            tool_call.status = "error"
            if sid == self._current_session_id and self._current_ai_bubble:
                self._current_ai_bubble.update_tool_card(tool_call.id, tool_call.result)

    def _format_error(self, error_msg: str | None) -> str:
        hint = ""
        if error_msg and "404" in error_msg:
            hint = t("chat.error.hint404", model=cfg.get(cfg.litellmDefaultModel))
        elif error_msg and ("401" in error_msg or "Unauthorized" in error_msg):
            hint = t("chat.error.hint401")
        return t("chat.error.requestFailed", error=error_msg, hint=hint)
