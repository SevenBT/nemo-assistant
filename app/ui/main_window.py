"""
Main floating window.

Layout:
  ┌─ TitleBar ───────────────────────────────────────────────────┐
  │ [≡] Nemo Assistant ── [聊天] [笔记] [画布] ── [便签] [截图]       │
  ├──────────────────────────────────────────────────────────────┤
  │ FluentWindow stackedWidget                                   │
  │  page 0: SessionPanel | ChatWidget + InputWidget             │
  │  page 1: Markdown workspace                                 │
  │  page 2: Canvas library                                      │
  └──────────────────────────────────────────────────────────────┘

主浮窗。无边框透明窗口，通过 stackedWidget 切换聊天、笔记和画布库。
"""
import logging
import threading

from PyQt6.QtCore import QDeadlineTimer, QEvent, QRect, Qt, QTimer, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QCursor
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QLabel,
    QSizePolicy,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from app.config.config import cfg
from app.i18n import t
from app.conversation.conversation_prompt_builder import ConversationPromptBuilder
from app.desktop.runtime import DesktopRuntime
from app.models.session import SOURCE_MANUAL
from app.ui.chat_session_controller import ChatSessionController
from app.ui.chat_widget import ChatWidget
from app.ui.edge_snap import EdgeSnapManager
from app.ui.input_widget import InputWidget
from app.desktop.hotkey_manager import HotkeyManager
from app.desktop.hotkey_actions import GROUPS, get_hotkey_actions, read_hotkeys
from app.ui.resize_filter import ResizeFilter
from app.ui.selection_controller import SelectionController
from app.desktop.selection_monitor import SelectionMonitor
from app.desktop.selection_scope import SelectionScope
from app.ui.session_panel import SessionPanel
from app.ui.sidebar_metrics import (
    LIST_SIDEBAR_COLLAPSE_WIDTH,
    LIST_SIDEBAR_DEFAULT_WIDTH,
    LIST_SIDEBAR_MAX_WIDTH,
    LIST_SIDEBAR_MIN_WIDTH,
    normalize_sidebar_width,
)
from app.ui.settings_window import SettingsWindow
from app.ui.style import (
    DEFAULT_THEME,
    THEMES,
    apply_theme,
    get_current_theme,
    set_window_corner_preference,
)
from app.ui.message_boxes import ask_confirmation
from app.ui.title_bar import TitleBar
from app.ui.toast import show_toast
from app.ui.tray_manager import TrayManager
from qfluentwidgets import FluentWindow, FluentIcon


# ─────────────────────────────────────────────────────────────────────
_NOTES_VIEW_INDEX = 1
_CANVAS_VIEW_INDEX = 2
logger = logging.getLogger(__name__)


class MainWindow(FluentWindow):
    # 将调度器后台回调 marshal 到主线程
    _notify_signal = pyqtSignal(str, str)  # 标题, 正文
    # 笔记内容更新信号 (note_id, title, content)
    note_updated = pyqtSignal(int, str, str)
    # 将 worker 线程的笔记创建回调 marshal 到主线程
    _note_created_signal = pyqtSignal()
    # 工具确认请求信号 (title, message, result_holder)
    _confirm_request = pyqtSignal(str, str, object)

    def __init__(
        self,
        runtime: DesktopRuntime,
        scheduler=None,
        note_mgr=None,
    ):
        super().__init__()
        # 替换 FluentWindow 默认的 FluentTitleBar。
        # 先断开旧标题栏的显示信号，再强制隐藏残留子控件。
        old_title_bar = self.titleBar
        self.navigationInterface.displayModeChanged.disconnect()
        self._title_bar = TitleBar(self)
        self.setTitleBar(self._title_bar)
        # setTitleBar 内部调用 deleteLater（异步），立即隐藏防止闪烁
        old_title_bar.hide()
        for child in old_title_bar.findChildren(QWidget):
            child.hide()
        # 清除 qframelesswindow 残留的 TitleBarButton（如红色关闭按钮）
        from qframelesswindow import TitleBarButton
        for btn in self.findChildren(TitleBarButton):
            btn.setFixedSize(0, 0)
            btn.hide()
            btn.deleteLater()

        if isinstance(runtime, DesktopRuntime):
            desktop_runtime = runtime
        else:
            if scheduler is None or note_mgr is None:
                raise TypeError("MainWindow requires a DesktopRuntime")
            desktop_runtime = DesktopRuntime(
                session_mgr=runtime,
                scheduler=scheduler,
                note_mgr=note_mgr,
            )
        self._runtime = desktop_runtime
        self._sessions = desktop_runtime.sessions
        self._scheduler = desktop_runtime.scheduler
        self._notes = desktop_runtime.notes
        self._notes_feature = desktop_runtime.notes_feature
        self._screenshot_feature = desktop_runtime.screenshot_feature
        self._canvas_feature = desktop_runtime.canvas_feature
        self._registry = desktop_runtime.registry
        self._trace_store = desktop_runtime.trace_store
        self._llm_gateway = desktop_runtime.llm_gateway
        self._memory_mgr = desktop_runtime.memory
        self._consolidator = desktop_runtime.consolidator
        self._dream = desktop_runtime.dream
        self._ocr_engine_service = self._screenshot_feature.ocr_engine_service
        self._snap_mgr: EdgeSnapManager | None = None

        self._build_window()
        self._canvas_library = None
        self._active_canvas_editor = None
        self._canvas_editor_listeners: set[int] = set()
        self._build_ui()
        self._screenshot_feature.attach(
            parent=self,
            on_capture_state_changed=self._on_capture_state_changed,
        )
        self._screenshot_controller = self._screenshot_feature.controller
        self._notes_feature.attach(
            parent=self,
            on_note_updated=self._on_note_updated,
            on_reminders_due=self._show_sticky_reminders,
        )
        self._sticky_note_controller = self._notes_feature.sticky_controller
        self._sticky_reminders = self._notes_feature.reminders
        self._sticky_reminder_cards = []
        self._init_tools()
        self._init_memory()
        self._prompt_builder = ConversationPromptBuilder(
            session_mgr=self._sessions,
            memory_mgr=self._memory_mgr,
            enabled_tools_provider=lambda: [tool.name for tool in self._registry.get_enabled()],
        )
        self._chat_session_controller = ChatSessionController(
            parent=self,
            session_mgr=self._sessions,
            llm_gateway=self._llm_gateway,
            registry=self._registry,
            prompt_builder=self._prompt_builder,
            chat=self._chat,
            input_widget=self._input,
            session_panel=self._session_panel,
            tool_status=self._tool_status,
            consolidator=self._consolidator,
            trace_store=self._trace_store,
            agent_worker_factory=self._runtime.agent_worker_factory,
        )
        self._chat_session_controller.chat_view_requested.connect(
            lambda: self._switch_view(0)
        )
        # 消息级操作（复制/重新生成/编辑）：气泡信号 → 会话控制器。
        # 必须在控制器创建之后连接（_build_ui 阶段控制器尚不存在）。
        self._chat.copy_message.connect(self._chat_session_controller.copy_reply)
        self._chat.regenerate_message.connect(
            self._chat_session_controller.regenerate_last
        )
        self._chat.edit_message.connect(self._chat_session_controller.edit_last)
        self._chat.open_canvas_requested.connect(self._open_chat_canvas)
        # 识图：每次截图动作新建一个会话，附上图片并按动作处理（自动发送或等输入）
        self._screenshot_feature.set_chat_callback(
            self._chat_session_controller.start_vision_session,
        )
        # 划词即行动：取词 → 弹动作条 → 分发到气泡/主窗/笔记库
        self._selection_scope = SelectionScope.from_config(cfg.get(cfg.selectionScope))
        cfg.selectionScope.valueChanged.connect(self._on_selection_scope_changed)
        self._selection_controller = SelectionController(
            self,
            note_mgr=self._notes,
            compose_callback=self._chat_session_controller.compose_in_reading,
            notify=self._notify_signal.emit,
            on_note_saved=self._note_created_signal.emit,
            allows_source=self._allows_selection_source,
        )
        self._scheduler.set_tool_manager(self._registry)
        self._scheduler.set_result_callback(self._on_scheduler_result)
        self._note_created_signal.connect(self._refresh_notes_workspace)
        self._init_sessions()
        self._resize_filter = ResizeFilter(self)
        self._resize_filter.install()
        self._snap_mgr = EdgeSnapManager(self)
        self._snap_mgr.set_enabled(cfg.get(cfg.edgeSnap))
        self._notify_signal.connect(self._on_notify)
        self._confirm_request.connect(self._on_confirm_request)

        # 启动时应用主题（palette + QSS + DWM 标题栏）
        self._reapply_theme()

    # ──────────────────────────────────────────── window setup
    # ──────────────────────────────────────────── window setup
    def _init_tools(self):
        self._canvas_feature.attach_converter(parent=self)
        self._canvas_conversion = self._canvas_feature.conversion
        self._canvas_store = self._canvas_feature.store
        self._runtime.initialize_tools(
            confirm_action=self._confirm_action,
            note_created=self._note_created_signal.emit,
            scheduler_result=self._on_scheduler_result,
            canvas_conversion=self._canvas_conversion.convert,
        )

    def _init_memory(self):
        """初始化记忆系统：Consolidator + Dream 定时器。"""
        # Dream 定时器：每小时执行一次
        self._dream_timer = QTimer(self)
        self._dream_timer.timeout.connect(self._run_dream)
        self._dream_timer.start(3600_000)

    def prepare_first_show(self, timeout_ms: int = 2000) -> None:
        """Warm the note editor before making the main window interactive.

        The first show happens exactly once: when the editor reports ready,
        when initialization fails, or when the timeout expires. A late startup
        signal is ignored so it cannot show, raise or focus the window again.
        """
        if getattr(self, "_first_show_started", False):
            return
        self._first_show_started = True
        deadline = QDeadlineTimer(max(0, timeout_ms), Qt.TimerType.PreciseTimer)
        check_timer = QTimer(self)
        check_timer.setInterval(25)
        workspace = None
        editor_finished = False
        waiting = True

        def finish_startup() -> None:
            nonlocal waiting
            if not waiting:
                return
            waiting = False
            check_timer.stop()
            check_timer.deleteLater()
            if workspace is not None:
                try:
                    workspace.editor_startup_finished.disconnect(on_editor_finished)
                except (TypeError, RuntimeError):
                    pass
                try:
                    workspace.finish_editor_preload()
                except Exception:
                    logger.exception("Could not finish the note editor warm-up")
            if not editor_finished:
                logger.info("Showing main window at note editor warm-up timeout")
            self.show()

        def check_startup() -> None:
            if not waiting:
                return
            if not editor_finished and not deadline.hasExpired():
                return
            finish_startup()

        def on_editor_finished(_ready: bool) -> None:
            nonlocal editor_finished
            if not waiting:
                return
            editor_finished = True
            finish_startup()

        check_timer.timeout.connect(check_startup)
        try:
            workspace = self._ensure_notes_workspace()
        except Exception:
            logger.exception("Could not prepare the note editor before showing the window")
            editor_finished = True
        else:
            workspace.editor_startup_finished.connect(on_editor_finished)
        check_timer.start()
        if workspace is not None and waiting:
            try:
                workspace.preload()
                if waiting:
                    workspace.start_editor_loading()
            except Exception:
                logger.exception("Could not preload the hidden note workspace")
                editor_finished = True
        check_startup()

    def _run_dream(self):
        """在后台线程执行 Dream，避免阻塞 UI。"""
        import threading
        threading.Thread(target=self._dream.run, daemon=True).start()

    def _confirm_action(self, title: str, message: str) -> bool:
        """
        危险操作确认弹窗，供 exec 等工具在工作线程中调用。

        通过信号将弹窗请求发回主线程，用 threading.Event 阻塞等待结果。
        信号携带一个 list 作为结果容器，主线程槽函数写入结果后 set event。
        """
        if threading.current_thread() is threading.main_thread():
            return self._show_confirm_dialog(title, message)

        # 工作线程：通过信号发回主线程
        result_holder = []  # 用 list 作为可变容器传递结果
        event = threading.Event()
        result_holder.append(event)  # [event] → 槽函数会 append True/False 再 set

        self._confirm_request.emit(title, message, result_holder)
        event.wait(timeout=120)  # 最多等 2 分钟
        return result_holder[1] if len(result_holder) > 1 else False

    @pyqtSlot(str, str, object)
    def _on_confirm_request(self, title: str, message: str, result_holder: list):
        """主线程槽：弹出确认对话框，将结果写回 result_holder。"""
        answer = self._show_confirm_dialog(title, message)
        result_holder.append(answer)
        # result_holder[0] 是 event
        result_holder[0].set()

    def _show_confirm_dialog(self, title: str, message: str) -> bool:
        """在主线程中显示确认对话框。"""
        return ask_confirmation(
            self,
            title,
            message,
            confirm_text=t("common.allow"),
            destructive=True,
        )

    def _build_window(self):
        sg = QApplication.primaryScreen().availableGeometry()

        from app.config.config import CONFIG_DIR
        config_file = CONFIG_DIR / "app_config.json"
        if config_file.exists():
            w = cfg.get(cfg.windowWidth)
            h = cfg.get(cfg.windowHeight)
            default_x = sg.x() + (sg.width() - w) // 2
            default_y = sg.y() + (sg.height() - h) // 2
            self.resize(w, h)
            self.move(default_x, default_y)
            self._is_maximized = cfg.get(cfg.windowMaximized)
            self._pre_max_geo = QRect(default_x, default_y, w, h)
            if self._is_maximized:
                self.setGeometry(sg)
        else:
            restore_width = sg.width() // 2
            restore_height = sg.height() * 2 // 3
            restore_x = sg.x() + (sg.width() - restore_width) // 2
            restore_y = sg.y() + (sg.height() - restore_height) // 2
            self._pre_max_geo = QRect(restore_x, restore_y, restore_width, restore_height)
            self._is_maximized = True
            self.setGeometry(sg)

        self._title_bar.update_max_btn(self._is_maximized)
        # Qt >= 6.10: qframelesswindow 使用 NoTitleBarBackgroundHint 仍会渲染系统关闭按钮，
        # 强制设置 FramelessWindowHint 来抑制它。
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        # 禁用 qframelesswindow 原生调整大小（WM_NCHITTEST），
        # 由 ResizeFilter 通过 setGeometry 处理，避免幽灵边框。
        self.setResizeEnabled(False)
        # 任务栏模式下不设置 Tool 标志，让窗口出现在任务栏中
        if cfg.get(cfg.minimizeTo) == "tray":
            self.setWindowFlag(Qt.WindowType.Tool, True)
        else:
            # taskbar 模式：设置窗口图标，不置顶
            from app.ui.tray_manager import _ICON_PATH
            from PyQt6.QtGui import QIcon
            self.setWindowIcon(QIcon(_ICON_PATH))
            # 恢复任务栏最小化/还原的原生动画（genie 吸入/弹出效果）。
            # 详见 _restore_taskbar_animation 的说明。
            self._restore_taskbar_animation()

    def _restore_taskbar_animation(self):
        """恢复任务栏最小化/还原的 Windows 原生动画（genie 效果）。

        genie 动画依赖窗口保留 WS_CAPTION 样式。qframelesswindow 的
        addWindowAnimation() 本会把 WS_CAPTION 加回，但本类在其之后调用
        setWindowFlag(FramelessWindowHint, True) 抑制 Qt 6.10+ 的系统关闭按钮，
        这会让 Qt 把窗口重建为 WS_POPUP 并再次剥掉 WS_CAPTION，导致动画消失
        （实测：MIN/MAX 样式在，但 CAPTION=False、POPUP=True，无动画）。

        修复：重新加回 WS_CAPTION。可视边框由 qframelesswindow 的
        WM_NCCALCSIZE 处理器裁成 0，所以外观仍是无边框（实测加回后窗口尺寸
        不变）。只加 WS_CAPTION，不加 WS_THICKFRAME——后者会重新引入原生
        调整大小与幽灵边框（本项目已禁用原生 resize，改用 ResizeFilter）。
        """
        import sys
        if sys.platform != "win32":
            return
        try:
            import win32con
            import win32gui
        except ImportError:
            return
        hwnd = int(self.winId())
        style = win32gui.GetWindowLong(hwnd, win32con.GWL_STYLE)
        if style & win32con.WS_CAPTION:
            return
        win32gui.SetWindowLong(hwnd, win32con.GWL_STYLE, style | win32con.WS_CAPTION)
        # SWP_FRAMECHANGED 让样式变更立即生效并重算非客户区。
        win32gui.SetWindowPos(
            hwnd, None, 0, 0, 0, 0,
            win32con.SWP_NOMOVE | win32con.SWP_NOSIZE
            | win32con.SWP_NOZORDER | win32con.SWP_FRAMECHANGED,
        )


    def _build_ui(self):
        # 隐藏左侧导航栏 — 导航已集成到标题栏中
        self.navigationInterface.hide()
        self.navigationInterface.setFixedWidth(0)
        # 重新连接 raise_ 到我们的标题栏（在 __init__ 中已断开）
        self.navigationInterface.displayModeChanged.connect(self._title_bar.raise_)
        # 调整内容区顶部边距以匹配自定义标题栏高度（默认为 48）
        self.widgetLayout.setContentsMargins(0, self._title_bar.height(), 0, 0)
        self.stackedWidget.setAnimationEnabled(False)

        # ── page 0: chat view ─────────────────────────────────────────
        chat_page = QWidget()
        chat_page.setObjectName("chatInterface")
        page_layout = QVBoxLayout(chat_page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.setSpacing(0)

        self._chat_splitter = QSplitter(Qt.Orientation.Horizontal)
        self._chat_splitter.setHandleWidth(6)
        # The session panel keeps an explicit minimum width of 0 so dragging
        # through the shared collapse threshold can hide it reliably.
        self._chat_splitter.setChildrenCollapsible(False)
        self._saved_session_width = normalize_sidebar_width(
            cfg.get(cfg.sessionPanelWidth), default=LIST_SIDEBAR_DEFAULT_WIDTH,
        )

        self._session_panel = SessionPanel()
        self._session_panel.session_selected.connect(self._on_session_select)
        self._session_panel.session_create_requested.connect(self._new_session)
        self._session_panel.session_delete_requested.connect(self._delete_session)
        self._session_panel.session_rename_requested.connect(self._rename_session)
        self._session_panel.session_settings_requested.connect(self._on_session_settings)
        self._session_panel.session_pin_requested.connect(self._on_session_pin)
        self._session_panel.session_reorder_requested.connect(self._on_session_reorder)
        self._session_panel.session_activate_reading_requested.connect(
            self._on_activate_reading
        )
        self._chat_splitter.addWidget(self._session_panel)

        self._chat_col = QVBoxLayout()
        self._chat_col.setContentsMargins(0, 0, 0, 0)
        self._chat_col.setSpacing(0)
        self._chat = ChatWidget()
        self._chat_col.addWidget(self._chat)
        self._tool_status = QLabel()
        self._tool_status.setObjectName("toolStatus")
        self._tool_status.hide()
        self._chat_col.addWidget(self._tool_status)
        self._input = InputWidget()
        self._input.submitted.connect(self._on_submit)
        self._input.edit_submitted.connect(self._on_edit_submit)
        self._input.edit_cancel_requested.connect(self._cancel_edit)
        self._input.cancel_requested.connect(self._cancel_worker)
        self._chat_col.addWidget(self._input)
        chat_col = self._chat_col

        self._chat.file_attached.connect(self._on_files_attached)
        chat_area = QFrame()
        chat_area.setObjectName("chatArea")
        chat_area.setLayout(chat_col)
        self._chat_splitter.addWidget(chat_area)
        self._chat_splitter.setStretchFactor(0, 0)  # 会话面板：固定宽度
        self._chat_splitter.setStretchFactor(1, 1)  # 聊天区域：占据剩余空间

        self._chat_splitter.splitterMoved.connect(self._on_splitter_moved)
        self._sidebar_dragging = False
        self._sidebar_drag_collapsed = False
        self._sidebar_drag_applying = False
        self._sidebar_drag_start_x = 0.0
        self._sidebar_drag_start_width = 0.0
        self._sidebar_drag_timer = QTimer(self)
        self._sidebar_drag_timer.setInterval(16)
        self._sidebar_drag_timer.timeout.connect(self._poll_sidebar_drag)
        self._chat_sidebar_handle = self._chat_splitter.handle(1)
        self._chat_sidebar_handle.installEventFilter(self)
        if QApplication.instance() is not None:
            QApplication.instance().installEventFilter(self)
        self._title_bar.set_chat_list_visible(True)

        page_layout.addWidget(self._chat_splitter)

        # ── page 1: Markdown workspace ───────────────────────────────
        self._notes_workspace = None
        self._sticky_drawer = None
        self._notes_page = QWidget()
        self._notes_page.setObjectName("notesInterface")
        self._notes_page.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        notes_layout = QVBoxLayout(self._notes_page)
        notes_layout.setContentsMargins(0, 0, 0, 0)

        self._canvas_page = QWidget()
        self._canvas_page.setObjectName("canvasInterface")
        canvas_layout = QVBoxLayout(self._canvas_page)
        canvas_layout.setContentsMargins(0, 0, 0, 0)

        # 注册页面到 FluentWindow（switchTo 需要）
        self.addSubInterface(chat_page, FluentIcon.CHAT, t("nav.chat"))
        self.addSubInterface(self._notes_page, FluentIcon.EDIT, t("nav.notes"))
        self.addSubInterface(self._canvas_page, FluentIcon.PENCIL_INK, t("nav.canvas"))

        # 保存页面引用供 _switch_view 使用
        self._pages = [chat_page, self._notes_page, self._canvas_page]

        self.setMinimumSize(320, 420)
        self.setMouseTracking(True)

    def _setup_tray(self):
        self._tray = TrayManager(self)
        self._tray.show_requested.connect(self._show_window)
        self._tray.settings_requested.connect(self._open_settings)
        self._tray.screenshot_requested.connect(self._start_screenshot)
        self._tray.quit_requested.connect(self._on_quit)
        self._tray.stickies_requested.connect(self._sticky_note_controller.open_manager)

    # ──────────────────────────────────────────── 快捷键
    def _setup_hotkeys(self):
        self._hotkey_mgr = HotkeyManager(self)
        self._hotkey_mgr.action_triggered.connect(self._on_hotkey_action)
        self._hotkey_mgr.selection_action_triggered.connect(self._on_selection_hotkey)
        self._tray.pause_hotkeys_requested.connect(self._toggle_hotkeys_paused)
        self._tray.shortcuts_requested.connect(self._show_shortcuts)
        self._hotkey_mgr.paused_changed.connect(self._tray.set_hotkeys_paused)
        cfg.selectionActions.valueChanged.connect(self._hotkey_mgr.reload)
        self._hotkey_mgr.start()

        # 划词浮标：鼠标拖选后在光标附近弹出动作条（可在设置中开关）
        self._selection_monitor = SelectionMonitor(self, allows_source=self._allows_selection_source)
        self._selection_monitor.selection_gesture.connect(
            self._on_selection_gesture
        )
        self._selection_monitor.set_enabled(cfg.get(cfg.selectionFloatEnabled))

    def _on_capture_state_changed(self, active: bool):
        if active:
            self._hotkey_mgr.suspend("screenshot")
            self._selection_controller.clear_popup()
        else:
            self._hotkey_mgr.resume("screenshot")

    def _on_selection_scope_changed(self, value):
        self._selection_scope = SelectionScope.from_config(value)
        self._selection_controller.clear_popup()

    def _allows_selection_source(self, source: int) -> bool:
        return (not self._screenshot_feature.active
                and not self._screenshot_feature.is_pin_window(source)
                and self._selection_scope.allows(source))

    def _on_selection_gesture(self, x: int, y: int, text: str, source: int):
        self._selection_controller.trigger_at(x, y, text, source=source)

    def _on_selection_hotkey(self, action: str, source: int):
        if action == "selection":
            self._selection_controller.trigger_at_cursor(source=source)
        else:
            self._selection_controller.trigger_shortcut(action.split(":", 1)[1], source=source)

    def _on_hotkey_action(self, action: str):
        if self._screenshot_feature.active:
            return
        handlers = {
            "screenshot": self._start_screenshot,
            "new_note": self._new_note_via_hotkey,
            "toggle_window": self._toggle_window_visibility,
            "quick_ask": self._quick_ask,
            "notes:new": self._new_markdown_note,
            "notes:open": self._open_notes,
            "notes:toggle": self._sticky_note_controller.toggle_visibility,
            "chat:new": self._new_chat_via_hotkey,
            "chat:copy": self._copy_last_reply,
            "system:settings": self._open_settings,
            "system:top": self._toggle_main_top,
            "system:pause": self._toggle_hotkeys_paused,
            "system:overview": self._show_shortcuts,
            "system:selection_float": self._toggle_selection_float,
        }
        handler = handlers.get(action)
        if handler:
            handler()

    def _toggle_hotkeys_paused(self):
        self._hotkey_mgr.set_paused(not self._hotkey_mgr.paused)

    def _toggle_selection_float(self):
        enabled = not cfg.get(cfg.selectionFloatEnabled)
        cfg.set(cfg.selectionFloatEnabled, enabled)
        cfg.save()
        self._selection_monitor.set_enabled(enabled)
        if not enabled:
            self._selection_controller.clear_popup()

    def _open_notes(self):
        self._show_window()
        self._switch_view(_NOTES_VIEW_INDEX)

    def _ensure_notes_workspace(self):
        notes_feature = getattr(self, "_notes_feature", None)
        if notes_feature is not None:
            self._notes_workspace = notes_feature.ensure_workspace(
                notes_page=self._notes_page,
                llm_gateway=self._llm_gateway,
                on_note_updated=self._on_note_updated,
                on_assistant_visibility=self._title_bar.set_notes_assistant_visible,
                on_sidebar_visibility=self._title_bar.set_notes_list_visible,
            )
        elif self._notes_workspace is None:
            from app.ui.notes_workspace import NotesWorkspace

            self._notes_workspace = NotesWorkspace(
                self._notes_page, self._notes, self._llm_gateway,
            )
            self._notes_workspace.note_updated.connect(self._on_note_updated)
            self._notes_workspace.assistantVisibilityChanged.connect(
                self._title_bar.set_notes_assistant_visible
            )
            self._notes_workspace.sidebarVisibilityChanged.connect(
                self._title_bar.set_notes_list_visible
            )
            self._notes_page.layout().addWidget(self._notes_workspace)
        self._title_bar.set_notes_assistant_visible(
            self._notes_workspace.is_assistant_visible()
        )
        self._title_bar.set_notes_list_visible(
            self._notes_workspace.is_list_visible()
        )
        return self._notes_workspace

    def _toggle_notes_assistant(self) -> None:
        workspace = getattr(self, "_notes_workspace", None)
        if workspace is None:
            return
        workspace.toggle_assistant()
        self._title_bar.set_notes_assistant_visible(workspace.is_assistant_visible())

    def _toggle_canvas_ai(self) -> None:
        editor = getattr(self, "_active_canvas_editor", None)
        if editor is None:
            library = getattr(self, "_canvas_library", None)
            editor = library.current_editor() if library is not None else None
        if editor is None:
            return
        toggle = getattr(editor, "toggle_ai_panel", None)
        if callable(toggle):
            toggle()
        is_visible = getattr(editor, "is_ai_visible", None)
        if callable(is_visible):
            self._title_bar.set_canvas_ai_visible(bool(is_visible()))

    def _ensure_canvas_library(self):
        if self._canvas_library is not None:
            return self._canvas_library
        page = self._canvas_page
        canvas_feature = getattr(self, "_canvas_feature", None)
        if canvas_feature is not None:
            self._canvas_library = canvas_feature.ensure_library(
                page=page,
                llm_gateway=self._llm_gateway,
                on_editor_changed=self._on_canvas_editor_changed,
                on_sidebar_visibility=self._title_bar.set_canvas_list_visible,
            )
        else:
            from app.ui.canvas_library import CanvasLibrary

            self._canvas_library = CanvasLibrary(
                store=getattr(self, "_canvas_store", None),
                llm_gateway=self._llm_gateway,
                parent=page,
            )
            self._canvas_library.currentEditorChanged.connect(
                self._on_canvas_editor_changed
            )
            self._canvas_library.sidebarVisibilityChanged.connect(
                self._title_bar.set_canvas_list_visible
            )
            page.layout().addWidget(self._canvas_library)
        return self._canvas_library

    def _on_canvas_editor_changed(self, editor) -> None:
        self._active_canvas_editor = editor
        if editor is None:
            self._title_bar.set_canvas_ai_available(False)
            return
        marker = id(editor)
        signal = getattr(editor, "aiVisibilityChanged", None)
        listeners = getattr(self, "_canvas_editor_listeners", None)
        if listeners is None:
            listeners = self._canvas_editor_listeners = set()
        if signal is not None and marker not in listeners:
            listeners.add(marker)
            signal.connect(
                lambda visible, current=editor: self._on_canvas_ai_visibility(current, visible)
            )
        is_visible = getattr(editor, "is_ai_visible", None)
        visible = bool(is_visible()) if callable(is_visible) else True
        self._title_bar.set_canvas_ai_available(True)
        self._title_bar.set_canvas_ai_visible(visible)

    def _on_canvas_ai_visibility(self, editor, visible: bool) -> None:
        if editor is self._active_canvas_editor:
            self._title_bar.set_canvas_ai_visible(bool(visible))

    def _open_sticky_manager(self):
        if not self.isActiveWindow():
            self._show_window()
        if self._sticky_drawer is None:
            notes_feature = getattr(self, "_notes_feature", None)
            if notes_feature is not None:
                self._sticky_drawer = notes_feature.create_drawer(
                    parent=self.stackedWidget,
                    on_close=self._close_sticky_manager,
                )
            else:
                from app.ui.sticky_note_drawer import StickyNoteDrawer

                self._sticky_drawer = StickyNoteDrawer(
                    self._notes, self._sticky_note_controller, self.stackedWidget,
                )
                self._sticky_drawer.close_requested.connect(self._close_sticky_manager)
            self.stackedWidget.installEventFilter(self)

        self._position_sticky_drawer()
        self._sticky_drawer.show()
        self._sticky_drawer.raise_()
        self._sticky_drawer.focus_search()
        self._title_bar.set_sticky_manager_open(True)

    def _toggle_sticky_manager(self):
        if self._sticky_drawer is not None and self._sticky_drawer.isVisible():
            self._close_sticky_manager()
        else:
            self._open_sticky_manager()

    def _close_sticky_manager(self):
        self._sticky_drawer.hide()
        self._title_bar.set_sticky_manager_open(False)

    def _position_sticky_drawer(self):
        area = self.stackedWidget.contentsRect()
        width = min(area.width(), 360, max(270, area.width() * 3 // 4))
        self._sticky_drawer.setGeometry(
            area.right() - width + 1, area.top(), width, area.height(),
        )

    def eventFilter(self, watched, event):
        if getattr(self, "_sidebar_dragging", False):
            if event.type() == QEvent.Type.MouseMove:
                buttons = event.buttons() if hasattr(event, "buttons") else Qt.MouseButton.NoButton
                if buttons & Qt.MouseButton.LeftButton:
                    global_position = event.globalPosition()
                    pointer_width = self._sidebar_drag_start_width + (
                        global_position.x() - self._sidebar_drag_start_x
                    )
                    self._apply_session_sidebar_drag_width(pointer_width)
                    # Keep QSplitter from applying its own clamped position
                    # after the custom drag update above.
                    return True
            elif (
                event.type() == QEvent.Type.MouseButtonRelease
                and hasattr(event, "button")
                and event.button() == Qt.MouseButton.LeftButton
            ):
                self._sidebar_drag_timer.stop()
                QTimer.singleShot(0, self._finish_session_sidebar_drag)
                # Let QSplitterHandle receive release so it releases mouse capture.
                return False
        if event.type() == QEvent.Type.Resize and watched is getattr(self, "stackedWidget", None):
            if self._sticky_drawer is not None:
                self._position_sticky_drawer()
        elif watched is getattr(self, "_chat_sidebar_handle", None):
            if event.type() in (QEvent.Type.Enter, QEvent.Type.HoverEnter):
                if not self._sidebar_dragging:
                    self._chat_sidebar_handle.setCursor(Qt.CursorShape.SplitHCursor)
            elif event.type() == QEvent.Type.MouseButtonPress:
                self._sidebar_dragging = True
                self._chat_sidebar_handle.setCursor(Qt.CursorShape.SplitHCursor)
                sizes = self._chat_splitter.sizes()
                self._sidebar_drag_start_width = float(sizes[0]) if sizes else 0.0
                self._sidebar_drag_start_x = (
                    event.globalPosition().x()
                    if hasattr(event, "globalPosition")
                    else QCursor.pos().x()
                )
            elif event.type() == QEvent.Type.MouseButtonRelease:
                self._sidebar_drag_timer.stop()
                QTimer.singleShot(0, self._finish_session_sidebar_drag)
        return super().eventFilter(watched, event)

    def _toggle_notes_list(self):
        if self._notes_workspace is not None:
            self._notes_workspace.toggle_list()

    def _toggle_canvas_list(self) -> None:
        if self._canvas_library is not None:
            self._canvas_library.toggle_sidebar()

    def _refresh_notes_workspace(self):
        self._notes_feature.refresh_workspace()

    def _on_note_trash_changed(self):
        self._refresh_notes_workspace()
        self._notes_feature.reconcile()

    def _new_markdown_note(self):
        self._open_notes()
        if self._notes_workspace is not None:
            self._notes_workspace._new_note()

    def _new_chat_via_hotkey(self):
        self._show_window()
        self._switch_view(0)
        self._chat_session_controller.new_session()
        self._input.focus()

    def _copy_last_reply(self):
        sid = self._chat_session_controller.current_session_id
        session = self._sessions.get(sid) if sid else None
        live = self._chat_session_controller._session_live.get(sid, {}).get("ai_msg")
        if session:
            for message in reversed(session.messages):
                if message is not live and message.role == "assistant" and message.content:
                    self._chat_session_controller.copy_reply(message)
                    break

    def _toggle_main_top(self):
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint,
                           not bool(self.windowFlags() & Qt.WindowType.WindowStaysOnTopHint))
        self._show_window()

    def _show_shortcuts(self):
        from PyQt6.QtWidgets import QDialogButtonBox, QTreeWidget, QTreeWidgetItem
        from app.ui.hotkey_settings_widget import _fmt
        from app.ui.style import ThemedDialog
        dialog = ThemedDialog(self)
        dialog.setWindowTitle(t("hotkeys.action.overview"))
        dialog.resize(640, 480)
        layout = QVBoxLayout(dialog)
        tree = QTreeWidget()
        tree.setHeaderLabels([t("hotkeys.actionColumn"), t("hotkeys.keyColumn")])
        bindings = read_hotkeys()
        for group in GROUPS:
            parent = QTreeWidgetItem(tree, [t(f"hotkeys.group.{group}")])
            for action in get_hotkey_actions():
                if action.group == group and bindings.get(action.id):
                    QTreeWidgetItem(parent, [action.label or t(action.label_key),
                        _fmt(bindings[action.id])])
        tree.expandAll()
        tree.resizeColumnToContents(0)
        tree.resizeColumnToContents(1)
        layout.addWidget(tree)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        self._hotkey_mgr.suspend("overview")
        try:
            dialog.exec()
        finally:
            self._hotkey_mgr.resume("overview")
            dialog.deleteLater()

    def _new_note_via_hotkey(self):
        self._sticky_note_controller.create_from_hotkey()

    def _toggle_window_visibility(self):
        if self.isVisible() and not self.isMinimized():
            if self._snap_mgr is not None and self._snap_mgr.is_snapped:
                self._snap_mgr.unsnap_full()
            else:
                self._persist_layout()
                cfg.save()
                self.hide()
        else:
            if self.isMinimized():
                self.showNormal()
            self.show()
            self.raise_()
            self.activateWindow()

    def _quick_ask(self):
        self._show_window()
        self._switch_view(0)
        self._input.focus()

    def _restore_pinned_notes(self):
        self._notes_feature.restore_pinned()

    def _on_note_updated(self, note_id: int, title: str, content: str):
        """笔记内容更新时，通知相关的桌面浮窗。"""
        self._sticky_note_controller.sync_note_update(note_id, title, content)
        self.note_updated.emit(note_id, title, content)

    # ──────────────────────────────────────────── 会话管理
    def _init_sessions(self):
        self._chat_session_controller.init_sessions()

    def _new_session(self, source: str = SOURCE_MANUAL):
        self._chat_session_controller.new_session(source)

    def _delete_session(self, sid: str):
        self._chat_session_controller.delete_session(sid)

    def _rename_session(self, sid: str, title: str):
        self._chat_session_controller.rename_session(sid, title)

    def _on_session_settings(self, sid: str):
        self._chat_session_controller.open_session_settings(sid)

    def _on_session_pin(self, sid: str, pinned: bool):
        self._chat_session_controller.pin_session(sid, pinned)

    def _on_session_reorder(self, ordered_ids: list):
        self._chat_session_controller.reorder_sessions(ordered_ids)

    def _on_activate_reading(self, sid: str):
        self._chat_session_controller.set_active_reading(sid)

    def _on_session_select(self, sid: str):
        self._chat_session_controller.select_session(sid)

    def _cancel_worker(self, sid: str | None = None):
        self._chat_session_controller.cancel_worker(sid)

    def _switch_session(self, sid: str):
        self._chat_session_controller.switch_session(sid)

    @pyqtSlot(list)
    def _on_files_attached(self, attachments: list):
        self._chat_session_controller.on_files_attached(attachments)

    # ──────────────────────────────────────────── 聊天
    @pyqtSlot(str)
    def _on_submit(self, text: str):
        self._chat_session_controller.submit(text)

    @pyqtSlot(str)
    def _on_edit_submit(self, text: str):
        self._chat_session_controller.submit_edit(text)

    def _cancel_edit(self):
        self._chat_session_controller.cancel_edit()

    # ──────────────────────────────────────────── 调度器回调
    def _on_scheduler_result(self, job_id: str, job_name: str, result: dict):
        data = result.get("data", {})
        if result.get("status") == "success":
            body = data.get("message") or t("scheduler.execSuccess")
        else:
            body = data.get("message") or t("scheduler.execFailed")
        self._notify_signal.emit(job_name, body)

    @pyqtSlot(str, str)
    def _on_notify(self, title: str, body: str):
        theme = THEMES.get(cfg.get(cfg.theme), THEMES[DEFAULT_THEME])
        show_toast(title, body, accent=theme["accent"])

    # ──────────────────────────────────────────── 对话框 / 窗口操作
    def _open_settings(self):
        existing = getattr(self, "_settings_dialog", None)
        if existing is not None and existing.isVisible():
            existing.raise_()
            existing.activateWindow()
            return

        dlg = SettingsWindow(
            hotkey_mgr=self._hotkey_mgr,
            registry=self._registry,
            session_mgr=self._sessions,
            on_sessions_changed=self._chat_session_controller.refresh_panel,
            note_mgr=self._notes,
            on_notes_changed=self._on_note_trash_changed,
            trace_store=self._trace_store,
            parent=self,
            on_session_deleted=self._chat_session_controller.forget_session_usage,
        )
        self._settings_dialog = dlg
        try:
            result = dlg.exec()
        finally:
            if getattr(self, "_settings_dialog", None) is dlg:
                self._settings_dialog = None
            dlg.deleteLater()
        if result:
            if self._snap_mgr is not None:
                self._snap_mgr.set_enabled(cfg.get(cfg.edgeSnap))
            if self._selection_monitor is not None:
                self._selection_monitor.set_enabled(
                    cfg.get(cfg.selectionFloatEnabled)
                )
            if cfg.get(cfg.theme) != self._applied_theme:
                self._reapply_theme()
            if not self.isVisible():
                self.show()

    def _reapply_theme(self):
        theme_name = cfg.get(cfg.theme)
        custom_qss = apply_theme(theme_name)
        self._applied_theme = theme_name
        self.setStyleSheet(custom_qss)
        # FluentWindow restores its own StackedWidget border during theme
        # updates; clear it after the window stylesheet is applied.
        self.stackedWidget.setStyleSheet(
            "StackedWidget { border: none; background: transparent; }"
        )
        theme = get_current_theme()
        for page, name in zip(
            getattr(self, "_pages", ()),
            ("chatInterface", "notesInterface", "canvasInterface"),
        ):
            page.setStyleSheet(
                f"#{name} {{ background: {theme['surface_raised']}; }}"
            )
        for window in self._sticky_note_controller._windows:
            window._apply_settings(theme_only=True)
        # 发送按钮图标色按 accent 亮度重算（浅色强调色下白箭头看不清）。
        self._input.refresh_theme()
        self._chat.refresh_theme()

    def _switch_view(self, index: int):
        if not 0 <= index < len(self._pages):
            return
        page = self._pages[index]
        if index == _NOTES_VIEW_INDEX:
            self._ensure_notes_workspace()
            self._title_bar.set_notes_assistant_visible(
                self._notes_workspace.is_assistant_visible()
            )
        if index == _CANVAS_VIEW_INDEX and self._canvas_library is None:
            self._ensure_canvas_library()
            self._title_bar.set_canvas_list_visible(
                self._canvas_library.is_sidebar_visible()
            )
        self.switchTo(page)
        self._title_bar.set_active_view(index)
        if index == _CANVAS_VIEW_INDEX:
            editor = self._canvas_library.current_editor() if self._canvas_library is not None else None
            self._on_canvas_editor_changed(editor)

    def _open_chat_canvas(self, document_id: str):
        self._switch_view(_CANVAS_VIEW_INDEX)
        try:
            opened = self._canvas_library.open_document(document_id)
        except (OSError, ValueError):
            opened = False
        if not opened:
            self._on_notify(t("nav.canvas"), t("canvas.chat.missing"))

    def showEvent(self, e):
        super().showEvent(e)
        self._sync_window_corner_preference()
        if not getattr(self, '_splitter_restored', False):
            self._splitter_restored = True
            session_width = normalize_sidebar_width(
                cfg.get(cfg.sessionPanelWidth), default=LIST_SIDEBAR_DEFAULT_WIDTH,
            )
            self._saved_session_width = session_width
            total = self._chat_splitter.width()
            if total > session_width:
                self._chat_splitter.setSizes([session_width, total - session_width])
            self._sync_session_panel_state()
            # Register desktop entry points when the main window becomes usable.
            self._setup_tray()
            self._setup_hotkeys()
            self._notes_feature.restore_pinned()
            QTimer.singleShot(0, self._notes_feature.start_reminders)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        # FluentWindow 会偏移 titleBar 为导航面板展开按钮留空间，
        # 但由于侧栏已隐藏，需要保持标题栏全宽。
        if hasattr(self, '_title_bar'):
            self._title_bar.move(0, 0)
            self._title_bar.resize(self.width(), self._title_bar.height())

    @property
    def is_maximized(self) -> bool:
        """自定义最大化状态。不用 Qt 原生 isMaximized()——无边框 +
        setResizeEnabled(False) 下原生 showMaximized/showNormal 不可靠。"""
        return getattr(self, '_is_maximized', False)

    def _sync_window_corner_preference(self) -> None:
        set_window_corner_preference(self, rounded=not self.is_maximized)

    def _minimize(self):
        """最小化窗口：根据配置选择隐藏到托盘或任务栏。"""
        if cfg.get(cfg.minimizeTo) == "taskbar":
            self.showMinimized()
        else:
            self._persist_layout()
            cfg.save()
            self.hide()

    def _hide_to_tray(self):
        """始终隐藏到托盘（关闭按钮专用）"""
        self._persist_layout()
        cfg.save()
        self.hide()

    def _toggle_maximize(self):
        """切换窗口最大化/还原状态。

        全程用 setGeometry 手动实现，不用原生 showMaximized/showNormal——
        无边框窗口 + setResizeEnabled(False) 下原生窗口状态会被 WM 反复
        钳制回全屏（见 CLAUDE.md：尺寸一律走 setGeometry）。
        """
        if self.is_maximized:
            geo = getattr(self, '_pre_max_geo', None)
            self._is_maximized = False
            if geo is not None and geo.isValid():
                self.setGeometry(geo)
            self._title_bar.update_max_btn(False)
        else:
            # 最大化前先取消边缘吸附
            if self._snap_mgr is not None and self._snap_mgr.is_snapped:
                self._snap_mgr.unsnap_full()

            self._pre_max_geo = self.geometry()

            sg = QApplication.primaryScreen().availableGeometry()
            self._is_maximized = True
            self.setGeometry(sg)
            self._title_bar.update_max_btn(True)
        self._sync_window_corner_preference()

    # ──────────────────────────────────────────── 截图
    def _start_screenshot(self):
        self._screenshot_feature.start()

    def _show_window(self):
        if self._snap_mgr is not None and self._snap_mgr.is_snapped:
            self._snap_mgr.unsnap_full()
        else:
            if self.isMinimized():
                self.showNormal()
            self.show()
            self.raise_()
            self.activateWindow()

    # ──────────────────────────────────────────── 窗口事件
    def nativeEvent(self, eventType, message):
        # 抑制标题栏右键的系统上下文菜单。
        # FluentWindow 对标题栏区域返回 HTCAPTION，导致 Windows 弹出系统菜单与自定义菜单重叠。
        if eventType == b"windows_generic_MSG":
            import ctypes.wintypes
            msg = ctypes.wintypes.MSG.from_address(int(message))
            WM_NCRBUTTONUP = 0x00A5
            if msg.message == WM_NCRBUTTONUP:
                return True, 0
        return super().nativeEvent(eventType, message)

    def moveEvent(self, event):
        super().moveEvent(event)
        if getattr(self, '_snap_mgr', None) is not None:
            self._snap_mgr.check_position()

    def enterEvent(self, event):
        super().enterEvent(event)
        if getattr(self, '_snap_mgr', None) is not None:
            self._snap_mgr.on_enter()

    def leaveEvent(self, event):
        super().leaveEvent(event)
        if getattr(self, '_snap_mgr', None) is not None:
            self._snap_mgr.on_leave()

    def _is_session_panel_visible(self) -> bool:
        sizes = self._chat_splitter.sizes()
        return bool(
            sizes and sizes[0] > 0 and not self._session_panel.isHidden()
        )

    def _sync_session_panel_state(self) -> None:
        self._title_bar.set_chat_list_visible(self._is_session_panel_visible())

    def _on_splitter_moved(self, pos, index):
        sizes = self._chat_splitter.sizes()
        if not sizes:
            return
        if sizes[0] > LIST_SIDEBAR_MAX_WIDTH:
            total = sum(sizes)
            self._set_sidebar_drag_sizes([
                LIST_SIDEBAR_MAX_WIDTH, max(0, total - LIST_SIDEBAR_MAX_WIDTH),
            ])
            sizes = self._chat_splitter.sizes()
        session_width = sizes[0]
        if self._sidebar_dragging:
            if self._sidebar_drag_applying:
                return
            self._apply_session_sidebar_drag_width(float(pos))
            return
        if session_width <= LIST_SIDEBAR_COLLAPSE_WIDTH:
            self._collapse_session_panel(remember=False)
            return
        if session_width > 0:
            self._saved_session_width = normalize_sidebar_width(
                session_width, default=self._saved_session_width,
            )
            cfg.set(cfg.sessionPanelWidth, self._saved_session_width)
            cfg.save()
        self._sync_session_panel_state()

    def _apply_session_sidebar_drag_width(self, pointer_width: float) -> None:
        sizes = self._chat_splitter.sizes()
        if not sizes:
            return
        if pointer_width <= LIST_SIDEBAR_COLLAPSE_WIDTH:
            if not self._sidebar_drag_collapsed:
                self._sidebar_drag_collapsed = True
                total = sum(sizes)
                self._chat_splitter.setChildrenCollapsible(True)
                self._set_sidebar_drag_sizes([0, total])
                self._sync_session_panel_state()
            return
        target = int(round(min(
            LIST_SIDEBAR_MAX_WIDTH,
            max(LIST_SIDEBAR_MIN_WIDTH, pointer_width),
        )))
        session_width = sizes[0]
        was_collapsed = self._sidebar_drag_collapsed
        if was_collapsed:
            self._sidebar_drag_collapsed = False
        if pointer_width <= LIST_SIDEBAR_MIN_WIDTH:
            if was_collapsed or abs(session_width - target) > 2:
                adjusted = list(sizes)
                delta = target - adjusted[0]
                adjusted[0] = target
                adjusted[1] = max(0, adjusted[1] - delta)
                self._set_sidebar_drag_sizes(adjusted)
            self._saved_session_width = LIST_SIDEBAR_MIN_WIDTH
            cfg.set(cfg.sessionPanelWidth, LIST_SIDEBAR_MIN_WIDTH)
            cfg.save()
            self._sync_session_panel_state()
            return
        if was_collapsed or abs(session_width - target) > 2:
            adjusted = list(sizes)
            delta = target - adjusted[0]
            adjusted[0] = target
            adjusted[1] = max(0, adjusted[1] - delta)
            self._set_sidebar_drag_sizes(adjusted)
            sizes = self._chat_splitter.sizes()
            session_width = sizes[0]
        if session_width > 0:
            self._saved_session_width = normalize_sidebar_width(
                session_width, default=self._saved_session_width,
            )
            cfg.set(cfg.sessionPanelWidth, self._saved_session_width)
            cfg.save()
        self._sync_session_panel_state()

    def _set_sidebar_drag_sizes(self, sizes: list[int]) -> None:
        self._sidebar_drag_applying = True
        try:
            self._chat_splitter.setSizes(sizes)
        finally:
            self._sidebar_drag_applying = False

    def _poll_sidebar_drag(self) -> None:
        if not self._sidebar_dragging:
            self._sidebar_drag_timer.stop()
            return
        pointer_width = self._sidebar_drag_start_width + (
            QCursor.pos().x() - self._sidebar_drag_start_x
        )
        sizes = self._chat_splitter.sizes()
        current_width = sizes[0] if sizes else 0
        collapsed_target = pointer_width <= LIST_SIDEBAR_COLLAPSE_WIDTH
        target = 0 if collapsed_target else int(round(min(
            LIST_SIDEBAR_MAX_WIDTH,
            max(LIST_SIDEBAR_MIN_WIDTH, pointer_width),
        )))
        if (
            self._sidebar_drag_collapsed != collapsed_target
            or abs(current_width - target) > 2
        ):
            self._apply_session_sidebar_drag_width(pointer_width)

    def _finish_session_sidebar_drag(self) -> None:
        self._sidebar_dragging = False
        self._sidebar_drag_timer.stop()
        self._chat_sidebar_handle.setCursor(Qt.CursorShape.ArrowCursor)
        if self._session_panel.isHidden():
            self._sidebar_drag_collapsed = False
            return
        sizes = self._chat_splitter.sizes()
        if not sizes:
            return
        session_width = sizes[0]
        if self._sidebar_drag_collapsed or session_width <= LIST_SIDEBAR_COLLAPSE_WIDTH:
            self._sidebar_drag_collapsed = False
            self._collapse_session_panel(remember=False)
            return
        self._chat_splitter.setChildrenCollapsible(False)
        if session_width < LIST_SIDEBAR_MIN_WIDTH:
            total = sum(sizes)
            self._chat_splitter.setSizes([
                LIST_SIDEBAR_MIN_WIDTH,
                max(0, total - LIST_SIDEBAR_MIN_WIDTH),
            ])
            self._saved_session_width = LIST_SIDEBAR_MIN_WIDTH
            cfg.set(cfg.sessionPanelWidth, LIST_SIDEBAR_MIN_WIDTH)
            cfg.save()
            self._sync_session_panel_state()

    def _collapse_session_panel(self, *, remember: bool = True) -> None:
        sizes = self._chat_splitter.sizes()
        total = max(sum(sizes), self._chat_splitter.width())
        session_width = sizes[0] if sizes else 0
        if remember and session_width > 0:
            self._saved_session_width = normalize_sidebar_width(
                session_width, default=self._saved_session_width,
            )
        self._chat_splitter.setChildrenCollapsible(True)
        self._chat_splitter.setSizes([0, total])
        self._session_panel.setVisible(False)
        self._sync_session_panel_state()

    def _expand_session_panel(self) -> None:
        sizes = self._chat_splitter.sizes()
        total = max(sum(sizes), self._chat_splitter.width())
        session_width = normalize_sidebar_width(
            self._saved_session_width, default=cfg.get(cfg.sessionPanelWidth),
        )
        self._chat_splitter.setChildrenCollapsible(False)
        self._session_panel.setVisible(True)
        self._chat_splitter.setSizes([session_width, max(0, total - session_width)])
        self._sync_session_panel_state()

    def _toggle_session_panel(self):
        if self._is_session_panel_visible():
            self._collapse_session_panel()
        else:
            self._expand_session_panel()

    def _persist_layout(self):
        """保存窗口尺寸与分栏宽度。

        窗口最大化或边缘吸附时 self.width()/height() 是全屏尺寸，不能持久化，
        否则下次启动会以全屏高度还原。这两种状态下保存还原后的"正常"尺寸。
        """
        sizes = self._chat_splitter.sizes()
        session_width = (
            sizes[0] if sizes[0] > 0
            else getattr(self, '_saved_session_width', LIST_SIDEBAR_DEFAULT_WIDTH)
        )

        normal_geo = self._normal_geometry()
        cfg.set(cfg.windowWidth, normal_geo.width())
        cfg.set(cfg.windowHeight, normal_geo.height())
        cfg.set(cfg.windowMaximized, self.is_maximized)
        cfg.set(cfg.sessionPanelWidth, normalize_sidebar_width(session_width))

    def _normal_geometry(self):
        """当前的"正常"几何：剔除最大化 / 边缘吸附带来的非常规尺寸。"""
        if self.is_maximized:
            # 最大化时还原目标存在 _pre_max_geo
            geo = getattr(self, '_pre_max_geo', None)
            if geo is not None and geo.isValid():
                return geo
        if self._snap_mgr is not None and self._snap_mgr.unsnapped_geo is not None:
            return self._snap_mgr.unsnapped_geo
        return self.geometry()

    # ──────────────────────────────────────────── 拦截关闭 → 隐藏到托盘
    def closeEvent(self, event):
        self._persist_layout()
        cfg.save()
        event.ignore()
        self.hide()

    def cleanup(self):
        """停止所有后台 worker，在应用退出前调用。"""
        from app.desktop.canvas_runtime import CanvasFeatureRuntime

        canvas_feature = getattr(self, "_canvas_feature", None)
        if not isinstance(canvas_feature, CanvasFeatureRuntime):
            canvas_feature = None
        if canvas_feature is not None:
            if not canvas_feature.close_editors():
                return False
        elif self._canvas_library is not None and not self._canvas_library.close_editors():
            return False
        if not self._notes_feature.shutdown():
            return False
        self._screenshot_feature.shutdown()
        self._hotkey_mgr.stop()
        if hasattr(self, "_selection_monitor"):
            self._selection_monitor.stop()
        self._chat_session_controller.cleanup()
        if canvas_feature is not None:
            canvas_feature.shutdown()
        elif hasattr(self, "_canvas_conversion"):
            self._canvas_conversion.shutdown()
        self._runtime.close()
        self._selection_controller.cleanup()
        return True

    def _show_sticky_reminders(self, note_ids):
        from app.ui.sticky_reminders import StickyReminderCard
        card = StickyReminderCard(self._sticky_reminders, self._sticky_note_controller, note_ids, self)
        self._sticky_reminder_cards.append(card)
        card.finished.connect(lambda _: self._sticky_reminder_cards.remove(card) if card in self._sticky_reminder_cards else None)
        card.show()
        screen = QApplication.primaryScreen().availableGeometry()
        card.move(screen.right() - card.width() - 20, screen.bottom() - card.height() - 20)

    def _on_quit(self):
        self._persist_layout()
        cfg.save()
        if self.cleanup():
            QApplication.instance().quit()
