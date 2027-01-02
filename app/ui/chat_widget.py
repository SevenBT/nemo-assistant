import math
import re
from collections.abc import Callable

import markdown as _md

from app.config.config import cfg
from app.i18n import t as _t

from PyQt6.QtCore import (
    QAbstractAnimation,
    QCoreApplication,
    Qt,
    QEvent,
    QMargins,
    QPoint,
    QSize,
    QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QSizePolicy,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import IndeterminateProgressBar, SmoothScrollArea, TransparentToolButton, FluentIcon

from app.models.message import Message, MessageRole
from app.ui.anchor_rail import AnchorRail, _AnchorPanel
from app.ui.tool_card import ToolSummaryWidget
from app.ui.file_card_widget import FileCardWidget
from app.ui.fonts import LatinTextHighlighter
from app.ui.image_preview_widget import ImagePreviewWidget


class TypingIndicator(QWidget):
    """Fluent 风格进度条，表示 AI 正在思考。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(24)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 4, 16, 4)

        self._bar = IndeterminateProgressBar()
        self._bar.setFixedHeight(3)
        layout.addWidget(self._bar)

    def start(self):
        self._bar.start()
        self.show()

    def stop(self):
        self._bar.stop()
        self.hide()


class _MessageText(QTextBrowser):
    """自适应高度的只读文本区域，替代 QLabel 以实现可靠的自动换行。"""

    _MAX_USER_WIDTH = 420  # max content width for user bubbles

    # 模型爱用 --- / *** / ___ 作分段分隔，markdown 渲染成 <hr>。这条 1px 细线
    # 在浮窗气泡里突兀，且分数 DPI 下滚动时抗锯齿相位抖动会闪。段落间本就有间距，
    # 直接删掉 <hr>（匹配渲染后的标签，源码三种写法一并覆盖）。
    _HR_RE = re.compile(r"<hr\s*/?>")

    def __init__(self, is_user: bool, parent=None):
        super().__init__(parent)
        self._is_user = is_user
        self.setReadOnly(True)
        self.setOpenExternalLinks(False)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setObjectName("userBubble" if is_user else "aiBubble")
        if is_user:
            self.setSizePolicy(
                QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred
            )
        else:
            self.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
            )
        self.document().setDocumentMargin(2)
        self.document().setDefaultStyleSheet(
            "p, li { line-height: 155%; } code { font-family: Consolas, monospace; }"
        )
        self._latin_highlighter = LatinTextHighlighter(self.document())
        self._max_width = 10_000
        self.set_font_size(cfg.get(cfg.contentFontSize))

    def set_font_size(self, size: int) -> None:
        font = QFont()
        font.setPixelSize(size)
        font.setWeight(QFont.Weight.Normal)
        self.setFont(font)
        self._fit()

    def set_max_width(self, width: int) -> None:
        """Cap user bubble content width so narrow windows shrink it."""
        self._max_width = max(60, int(width))
        if self._is_user:
            self._fit()

    def set_text(self, text: str):
        if text:
            html = _md.markdown(
                text,
                extensions=["fenced_code", "tables", "nl2br"],
            )
            html = self._HR_RE.sub("", html)
            self.setHtml(html)
        else:
            self.setPlainText("")
        self._fit()

    def _tight_document_height(self) -> int:
        """Measure rendered blocks without trailing line-height/paragraph space."""
        document = self.document()
        layout = document.documentLayout()
        bottom = 0.0
        block = document.begin()
        while block.isValid():
            rect = layout.blockBoundingRect(block)
            if rect.isValid():
                bottom = max(bottom, rect.bottom())
            block = block.next()
        if bottom <= 0:
            return 0
        return math.ceil(bottom + document.documentMargin())

    def _fit(self):
        if self._is_user:
            # 让文档自由流动以获取理想宽度
            self.document().setTextWidth(-1)
            ideal_w = int(self.document().idealWidth()) + 4
            use_w = min(ideal_w, self._MAX_USER_WIDTH, self._max_width)
            self.document().setTextWidth(use_w)
            h = self._tight_document_height()
            self.setFixedWidth(use_w)
            self.setFixedHeight(max(h, 20))
        else:
            vp_w = max(self.viewport().width(), 60)
            self.document().setTextWidth(vp_w)
            h = self._tight_document_height()
            self.setFixedHeight(max(h, 20))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()

    def sizeHint(self) -> QSize:
        self._fit()
        return QSize(super().sizeHint().width(), self.maximumHeight())


class MessageBubble(QFrame):
    """
    渲染单条消息（用户或 AI）。

    AI 气泡支持折叠的工具摘要：
      [工具摘要]  ← 单行 "已调用 N 个工具"，可展开
      [回复文本]  ← 最终回复内容

    悬停时底部浮现操作条：AI 气泡可复制/重新生成，用户气泡可编辑。
    操作条默认只对「最后一轮」气泡启用（由 ChatWidget 控制），符合
    「只重生/编辑最后一条」的语义，避免改动中间历史。
    """

    # 携带本气泡的 Message，交由上层（控制器）决定如何处理。
    copy_requested = pyqtSignal(object)
    regenerate_requested = pyqtSignal(object)
    edit_requested = pyqtSignal(object)
    open_canvas_requested = pyqtSignal(str)
    # 文本实际完成布局后发出，ChatWidget 据此在新 maximum 上执行受控回底。
    content_rendered = pyqtSignal()

    # 流式渲染去抖窗口：窗口内到达的多个 token 合并成一次 markdown 重渲染。
    _RENDER_INTERVAL_MS = 40

    def __init__(self, message: Message, parent=None):
        super().__init__(parent)
        self._is_user = message.role == MessageRole.USER
        self._message = message
        self._text = message.content or ""
        self._rendered_text = self._text
        self._tool_summary: ToolSummaryWidget | None = None
        self._actions: QWidget | None = None
        self._actions_enabled = False
        # 流式渲染去抖：挂起的待渲染文本与合并定时器。
        self._pending_text: str | None = None
        self._render_timer: QTimer | None = None
        # 外层容器透明，只作布局；带背景的气泡本体是内层 self._frame。
        # 操作条放在气泡本体「之外、下方」，悬停显示时不会撑高气泡本身。
        self.setObjectName("bubbleContainer")
        if self._is_user:
            self.setSizePolicy(
                QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred
            )
        self._build(message)

    @property
    def is_user(self) -> bool:
        return self._is_user

    @property
    def message(self) -> Message:
        return self._message

    def bind_message(self, message: Message) -> None:
        """Retarget message actions while preserving the merged bubble UI."""
        if (message.role == MessageRole.USER) != self._is_user:
            raise ValueError("message role does not match bubble type")
        self._message = message

    @property
    def text(self) -> str:
        return self._text

    def _build(self, message: Message):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(2)

        # 气泡本体：带背景/边框的内层 frame，只装内容，悬停不受操作条影响。
        self._frame = QFrame(self)
        self._frame.setObjectName("userMessage" if self._is_user else "aiMessage")
        self._frame.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        if self._is_user:
            # 用户气泡按内容自适应宽度（右对齐）。
            self._frame.setSizePolicy(
                QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred
            )
        else:
            # AI 气泡撑满内容列宽，否则回复框会被压成半宽。
            self._frame.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
            )
        layout = QVBoxLayout(self._frame)
        if self._is_user:
            layout.setContentsMargins(10, 2, 10, 2)
        else:
            layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(6)

        # 附件区域 — 仅用户消息显示
        if self._is_user and message.attachments:
            attachments_widget = QWidget()
            attachments_widget.setObjectName("attachmentsContainer")
            attachments_layout = QVBoxLayout(attachments_widget)
            attachments_layout.setContentsMargins(0, 4, 0, 4)
            attachments_layout.setSpacing(4)

            for attachment in message.attachments:
                if attachment.is_image():
                    widget = ImagePreviewWidget(attachment)
                else:
                    widget = FileCardWidget(attachment)
                attachments_layout.addWidget(widget)

            layout.addWidget(attachments_widget)

        # 工具摘要区域 — 仅 AI 消息显示
        if not self._is_user:
            self._tool_summary = ToolSummaryWidget()
            self._tool_summary.open_canvas_requested.connect(self.open_canvas_requested)
            layout.addWidget(self._tool_summary)
            # 填充已有的工具调用（load_session 使用）
            for tc in message.tool_calls:
                self._tool_summary.add_tool(tc.id, tc.name)
                if tc.result is not None:
                    self._tool_summary.update_tool(tc.id, tc.result)
            self._tool_summary.setVisible(bool(message.tool_calls))

        self._content = _MessageText(self._is_user)
        self._content.set_text(message.content or "")
        # 空的 AI 内容先隐藏，有文本到达时再显示
        if not self._is_user and not message.content:
            self._content.hide()
        layout.addWidget(self._content)

        if self._is_user:
            # 右对齐让用户气泡贴右；AI 气泡不设对齐，撑满内容列宽。
            outer.addWidget(self._frame, alignment=Qt.AlignmentFlag.AlignRight)
        else:
            outer.addWidget(self._frame)

        # 操作条在气泡本体之外、下方。用固定高度容器承托，隐藏时也占位，
        # 悬停显示不引起布局跳动（气泡不再变高）。
        self._actions = self._build_actions()
        self._actions_holder = QWidget(self)
        self._actions_holder.setObjectName("bubbleActionsHolder")
        holder_layout = QHBoxLayout(self._actions_holder)
        holder_layout.setContentsMargins(0, 0, 0, 0)
        holder_layout.setSpacing(0)
        if self._is_user:
            holder_layout.addStretch(1)
            holder_layout.addWidget(self._actions)
        else:
            holder_layout.addWidget(self._actions)
            holder_layout.addStretch(1)
        self._actions_holder.setFixedHeight(22)
        outer.addWidget(self._actions_holder)
        self._actions.hide()

    def _build_actions(self) -> QWidget:
        """底部悬停操作条：AI=复制/重新生成，用户=复制/编辑。"""
        bar = QWidget(self)
        bar.setObjectName("bubbleActions")
        row = QHBoxLayout(bar)
        row.setContentsMargins(2, 0, 2, 0)
        row.setSpacing(2)

        def _btn(icon, tip, slot) -> TransparentToolButton:
            b = TransparentToolButton(icon, bar)
            b.setFixedSize(20, 20)
            b.setIconSize(QSize(12, 12))
            b.setToolTip(tip)
            b.clicked.connect(slot)
            row.addWidget(b)
            return b

        self._copy_btn = _btn(
            FluentIcon.COPY, _t("chat.action.copy"), self._on_copy_clicked
        )
        if self._is_user:
            _btn(FluentIcon.EDIT, _t("chat.action.edit"),
                 lambda: self.edit_requested.emit(self._message))
        else:
            _btn(FluentIcon.SYNC, _t("chat.action.regenerate"),
                 lambda: self.regenerate_requested.emit(self._message))
        return bar

    def _on_copy_clicked(self):
        """复制后把按钮图标临时切成对号，短暂后还原——无需弹通知。"""
        self.copy_requested.emit(self._message)
        self._copy_btn.setIcon(FluentIcon.ACCEPT)
        QTimer.singleShot(1500, self._restore_copy_icon)

    def _restore_copy_icon(self):
        # 气泡可能已被销毁（重新生成/切会话），忽略即可。
        try:
            self._copy_btn.setIcon(FluentIcon.COPY)
        except RuntimeError:
            pass

    def set_actions_enabled(self, enabled: bool):
        """是否允许显示操作条（仅最后一轮气泡开启）。"""
        self._actions_enabled = enabled
        if not enabled and self._actions is not None:
            self._actions.hide()

    def enterEvent(self, event):
        super().enterEvent(event)
        if self._actions_enabled and self._actions is not None:
            # 空 AI 气泡（还没有内容）不显示操作条。
            if not self._is_user and not self._text:
                return
            self._actions.show()

    def leaveEvent(self, event):
        super().leaveEvent(event)
        if self._actions is not None:
            self._actions.hide()

    # -- 内部 --------------------------------------------------------

    # -- 公开 API -------------------------------------------------------

    def add_tool_card(self, call_id: str, name: str, params: dict):
        """向摘要组件添加一个待处理的工具调用。"""
        if self._is_user or not self._tool_summary:
            return
        self._tool_summary.add_tool(call_id, name)
        self._tool_summary.show()

    def update_tool_card(self, call_id: str, result: dict):
        """更新工具调用的最终结果。"""
        if self._tool_summary:
            self._tool_summary.update_tool(call_id, result)

    def refresh_theme(self) -> None:
        if self._tool_summary:
            self._tool_summary.refresh_theme()

    def set_content_font_size(self, size: int) -> None:
        self._content.set_font_size(size)

    def _bubble_chrome_width(self) -> int:
        """Horizontal space used by the frame's layout margins and QSS padding."""
        self._frame.ensurePolished()
        layout = self._frame.layout()
        margins = layout.contentsMargins() if layout is not None else QMargins()
        box = self._frame.contentsMargins()
        return (margins.left() + margins.right() + box.left() + box.right())

    def set_available_width(self, width: int) -> None:
        """Constrain bubble content to the chat column for the current viewport."""
        if not self._is_user:
            return
        self._content.set_max_width(max(60, width - self._bubble_chrome_width()))

    def clear_text(self) -> None:
        """清空并隐藏文本区域（工具调用开始时调用）。"""
        if self._is_user:
            return
        self._cancel_pending_render()
        self._text = ""
        self._rendered_text = ""
        self._content.set_text("")
        self._content.hide()

    def set_content_streaming(self, text: str) -> None:
        """流式增量更新：合并 ~40ms 内到达的多个 chunk，只重渲染一次。

        每个 token 都重跑一遍「累积全文」的 markdown 解析 + 全量文本布局，
        长回复下是 O(n²) 的主线程开销，token 越多越卡。这里用去抖定时器把
        窗口内的多次更新压成一次渲染，稳定住 CPU 占用与滚动流畅度。
        持久化 Message 由控制器唯一写入；气泡只维护展示状态并延后重渲染。
        """
        self._text = text
        self._pending_text = text
        if self._render_timer is None:
            self._render_timer = QTimer(self)
            self._render_timer.setSingleShot(True)
            self._render_timer.timeout.connect(self._flush_pending_render)
        if not self._render_timer.isActive():
            self._render_timer.start(self._RENDER_INTERVAL_MS)

    def _flush_pending_render(self) -> None:
        if self._pending_text is None:
            return
        text = self._pending_text
        self._pending_text = None
        if text != self._rendered_text:
            self._content.set_text(text)
            self._rendered_text = text
        if not self._is_user:
            self._content.setVisible(bool(text))
        self.content_rendered.emit()

    def _cancel_pending_render(self) -> None:
        self._pending_text = None
        if self._render_timer is not None and self._render_timer.isActive():
            self._render_timer.stop()

    def set_content(self, text: str) -> None:
        """立即设置回复文本内容（终态：完成/出错/取消），并取消挂起的去抖渲染。"""
        self._cancel_pending_render()
        self._text = text
        if text != self._rendered_text:
            self._content.set_text(text)
            self._rendered_text = text
        if not self._is_user:
            self._content.setVisible(bool(text))
        self.content_rendered.emit()


class ChatWidget(QWidget):
    """可滚动的消息列表，支持拖放文件附件。"""

    file_attached = pyqtSignal(list)  # 发射 Attachment 列表
    copy_message = pyqtSignal(object)       # 复制某条 AI 回复（Message）
    regenerate_message = pyqtSignal(object)  # 重新生成某条 AI 回复（Message）
    edit_message = pyqtSignal(object)        # 编辑某条用户消息（Message）
    open_canvas_requested = pyqtSignal(str)

    _MAX_CONTENT_WIDTH = 760  # content column max width; centered when viewport is wider
    _PANEL_RAIL_GAP = 6       # 锚点面板与轨道之间的间隙
    _PANEL_CONTENT_GAP = 16   # 锚点面板与对话内容右边缘的最小间隙
    _SESSION_LOAD_BATCH_SIZE = 4
    _SESSION_LOAD_YIELD_MS = 1
    # Long conversations are windowed: build the newest 80 entries first,
    # prepend 40 older entries near the top and append 40 newer ones near the
    # bottom, keeping at most 160 rendered bubbles alive.
    _INITIAL_SESSION_ENTRIES = 80
    _OLDER_SESSION_PAGE_SIZE = 40
    _MAX_LOADED_SESSION_ENTRIES = 160
    _TOP_LOAD_THRESHOLD_PX = 120
    _BOTTOM_LOAD_THRESHOLD_PX = 120

    def __init__(self, parent=None):
        super().__init__(parent)
        self._bubbles: list[MessageBubble] = []
        self._font_resize_timer = QTimer(self)
        self._font_resize_timer.setSingleShot(True)
        self._font_resize_timer.setInterval(120)
        self._font_resize_timer.timeout.connect(self._apply_content_font_size)
        cfg.contentFontSize.valueChanged.connect(self._schedule_content_font_resize)
        self._session_load_generation = 0
        self._session_entries: list[tuple[str, Message]] = []
        self._entry_bubbles: dict[int, MessageBubble] = {}
        self._loaded_start = 0
        self._loaded_end = 0
        self._build_queue: list[int] = []
        self._build_cursor = 0
        self._build_operation: str | None = None
        self._view_operation: str | None = None
        self._view_anchor_entry: int | None = None
        self._restore_anchor: tuple[int, int] | None = None
        self._session_load_entries: list[tuple[str, object]] = []
        self._session_load_index = 0
        self._session_load_callback: Callable[[], None] | None = None
        self._session_load_timer = QTimer(self)
        self._session_load_timer.setSingleShot(True)
        self._session_load_timer.timeout.connect(self._load_session_batch)
        self._session_view_timer = QTimer(self)
        self._session_view_timer.setSingleShot(True)
        self._session_view_timer.timeout.connect(self._finish_session_view_update)
        self._session_view_generation = 0
        self._suppress_scroll_loading = False
        self._top_load_armed = True
        self._bottom_load_armed = True
        self._last_scroll_value = 0
        self._available_width = self._MAX_CONTENT_WIDTH
        self._scroll_timer = QTimer(self)
        self._scroll_timer.setSingleShot(True)
        self._scroll_timer.timeout.connect(self._scroll_bottom)
        self._anchor_timer = QTimer(self)
        self._anchor_timer.setSingleShot(True)
        self._anchor_timer.timeout.connect(self._rebuild_anchors)
        # 流式输出默认跟随底部；用户滚轮/拖动滚动条/点锚点后暂停，
        # 直到用户自己回到底部或开始新的会话轮次。
        self._auto_follow_stream = True
        self.setAcceptDrops(True)
        self._build()

    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)

        self._scroll = SmoothScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setObjectName("chatScroll")
        # 用 ID 选择器把透明背景限定在 viewport 自身。裸样式（无选择器）会级联到
        # viewport 的所有子控件，覆盖掉气泡的 #userMessage 背景，导致用户气泡底色不可见。
        self._scroll.viewport().setObjectName("chatViewport")
        self._scroll.viewport().setStyleSheet(
            "#chatViewport { background: transparent; }"
        )

        self._inner = QWidget()
        self._inner.setObjectName("chatInner")
        self._inner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._inner.setAutoFillBackground(False)
        self._inner.setStyleSheet("#chatInner { background: transparent; }")
        self._layout = QVBoxLayout(self._inner)
        self._layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._layout.setSpacing(16)
        self._layout.setContentsMargins(16, 20, 16, 20)

        self._scroll.setWidget(self._inner)
        self._scroll.viewport().installEventFilter(self)
        root.addWidget(self._scroll)

        # 问题锚点轨道：覆盖在 viewport 右侧（滚动条内侧）
        self._anchor_rail = AnchorRail(self._scroll.viewport())
        self._anchor_rail.anchor_clicked.connect(self._scroll_to_anchor)
        self._anchor_rail.hide()
        self._scroll.verticalScrollBar().valueChanged.connect(
            self._on_scroll_changed
        )
        # SmoothScrollArea 隐藏原生滚动条，用户实际操作的是 delegate 的
        # 自定义 vScrollBar。其 handle/箭头不会可靠发 sliderPressed，因此直接
        # 监听滚动条及全部子控件的真实鼠标事件。
        custom_bar = self._scroll.delegate.vScrollBar
        for widget in (custom_bar, *custom_bar.findChildren(QWidget)):
            widget.installEventFilter(self)

        # 悬停时弹出的问题列表面板（整体框 + 主题背景）
        self._anchor_panel = _AnchorPanel(self._scroll.viewport())
        self._anchor_panel.row_clicked.connect(self._on_panel_row_clicked)
        self._anchor_rail.entered.connect(self._show_anchor_panel)
        self._anchor_rail.left.connect(self._maybe_hide_anchor_panel)
        self._anchor_rail.hover_anchor.connect(self._anchor_panel.set_active)
        self._anchor_panel.entered.connect(self._cancel_hide_panel)
        self._anchor_panel.left.connect(self._maybe_hide_anchor_panel)
        self._hide_panel_timer = QTimer(self)
        self._hide_panel_timer.setSingleShot(True)
        self._hide_panel_timer.setInterval(150)
        self._hide_panel_timer.timeout.connect(self._anchor_panel.hide)

        # 会话切换期间遮住尚未稳定的布局，避免用户看到旧内容被逐步替换，
        # 或看到文本高度连续调整。加载结束后在同一个呈现步骤中隐藏。
        self._session_loading_cover = QFrame(self._scroll.viewport())
        self._session_loading_cover.setObjectName("sessionLoadingCover")
        self._session_loading_cover.setAttribute(
            Qt.WidgetAttribute.WA_StyledBackground, True
        )
        self._session_loading_cover.setStyleSheet(
            "#sessionLoadingCover { background: #ffffff; }"
        )
        self._session_loading_cover.hide()

        # 打字指示器在底部（滚动区域外）
        self._typing = TypingIndicator()
        root.addWidget(self._typing)
        self._typing.hide()

    # -- public ----------------------------------------------------------

    def eventFilter(self, obj, event):
        event_type = event.type()
        if obj is self._scroll.viewport():
            if event_type == QEvent.Type.Resize:
                self._update_inner_margins(event.size().width())
                self._reposition_rail()
                self._resize_session_loading_cover()
            elif event_type == QEvent.Type.Wheel:
                # 在底部继续向下滚不改变位置，应继续跟随；向上滚或尚未到底
                # 时滚动，才表示用户接管位置。
                delta = event.angleDelta().y()
                sb = self._scroll.verticalScrollBar()
                has_scroll_range = sb.maximum() > sb.minimum()
                is_down_at_bottom = delta < 0 and sb.value() >= sb.maximum()
                if has_scroll_range and delta and not is_down_at_bottom:
                    self._pause_auto_follow()
        else:
            custom_bar = self._scroll.delegate.vScrollBar
            is_scroll_control = obj is custom_bar or custom_bar.isAncestorOf(obj)
            if is_scroll_control and event_type == QEvent.Type.MouseButtonPress:
                self._pause_auto_follow()
            elif is_scroll_control and event_type == QEvent.Type.MouseButtonRelease:
                # 箭头 clicked 会在 release 处理后启动 SmoothScrollBar 动画；零延迟
                # 回调执行时原生滚动条可能仍在底部，不能据此过早恢复自动跟随。
                QTimer.singleShot(0, self._resume_auto_follow_after_scroll_release)
        return super().eventFilter(obj, event)

    def _reposition_rail(self):
        """让锚点轨道贴在 viewport 右侧、滚动条内侧。"""
        vp = self._scroll.viewport()
        w = self._anchor_rail.width()
        # 右侧留出滚动条宽度（约 12px）的内边距
        x = vp.width() - w - 12
        self._anchor_rail.setGeometry(x, 0, w, vp.height())
        self._anchor_rail.raise_()
        self._anchor_rail.relayout()
        if self._anchor_panel.isVisible():
            self._position_anchor_panel()

    def _resize_session_loading_cover(self):
        """让切换遮罩始终覆盖聊天视口，避免布局调整过程闪现。"""
        if hasattr(self, "_session_loading_cover"):
            self._session_loading_cover.setGeometry(self._scroll.viewport().rect())

    def _begin_session_view_transition(self):
        """在重建会话视图前显示不透明遮罩。"""
        self._resize_session_loading_cover()
        self._session_loading_cover.show()
        self._session_loading_cover.raise_()

    # -- 锚点面板联动 -----------------------------------------------------

    def _on_scroll_changed(self, *_args):
        sb = self._scroll.verticalScrollBar()
        value = sb.value()
        maximum = sb.maximum()
        if not self._suppress_scroll_loading:
            self._maybe_load_window_near_edges(value, maximum)
        self._last_scroll_value = value
        self._refresh_anchor_positions()
        self._anchor_rail.refresh()
        self._anchor_panel.set_active(self._anchor_rail.active_index())
        self._resume_auto_follow_at_bottom()

    def _resume_auto_follow_after_scroll_release(self) -> None:
        """滚动控件释放且没有待完成动画时，按最终位置恢复跟随。"""
        custom_bar = self._scroll.delegate.vScrollBar
        animation = getattr(custom_bar, "ani", None)
        if (
            animation is not None
            and animation.state() == QAbstractAnimation.State.Running
        ):
            return
        self._resume_auto_follow_at_bottom()

    def _resume_auto_follow_at_bottom(self) -> None:
        """当前位置在底部时恢复流式自动跟随。"""
        sb = self._scroll.verticalScrollBar()
        if sb.value() >= sb.maximum():
            self._auto_follow_stream = True

    def _pause_auto_follow(self) -> None:
        """用户主动指定滚动位置时，暂停流式自动回底。"""
        self._auto_follow_stream = False

    def _show_anchor_panel(self):
        self._hide_panel_timer.stop()
        anchors = self._anchor_rail.anchors()
        if not anchors:
            return
        texts = [str(t).strip() or _t("chat.emptyMessage") for _, t in anchors]
        texts = [" ".join(t.split()) for t in texts]
        # 面板宽度受限于「对话内容右边缘」与轨道之间的空隙，留固定间隙不遮盖对话
        vp = self._scroll.viewport()
        side = max(16, (vp.width() - self._MAX_CONTENT_WIDTH) // 2)
        content_right = vp.width() - side
        gap = (self._anchor_rail.x() - self._PANEL_RAIL_GAP) - (
            content_right + self._PANEL_CONTENT_GAP
        )
        max_w = max(self._anchor_panel._MIN_W, gap)
        max_h = max(60, vp.height() - 8)
        self._anchor_panel.set_items(
            texts, self._anchor_rail.active_index(), max_w, max_h
        )
        self._position_anchor_panel()
        self._anchor_panel.show()
        self._anchor_panel.raise_()

    def _position_anchor_panel(self):
        """面板右边缘贴近轨道左侧，垂直居中于 viewport。"""
        vp = self._scroll.viewport()
        panel = self._anchor_panel
        x = self._anchor_rail.x() - panel.width() - self._PANEL_RAIL_GAP
        y = (vp.height() - panel.height()) // 2
        y = max(4, min(y, vp.height() - panel.height() - 4))
        panel.move(max(4, x), y)

    def _cancel_hide_panel(self):
        self._hide_panel_timer.stop()

    def _maybe_hide_anchor_panel(self):
        # 延迟隐藏，给鼠标从轨道移到面板的过渡留出时间
        self._hide_panel_timer.start()

    def _on_panel_row_clicked(self, idx: int):
        anchors = self._anchor_rail.anchors()
        if 0 <= idx < len(anchors):
            self._scroll_to_anchor(idx)
            self._anchor_panel.hide()

    def _update_inner_margins(self, viewport_width: int):
        """当视口宽度超过最大内容宽度时，用等距侧边距保持内容居中。"""
        side = max(16, (viewport_width - self._MAX_CONTENT_WIDTH) // 2)
        self._layout.setContentsMargins(side, 20, side, 20)
        self._available_width = max(120, viewport_width - 2 * side)
        for bubble in self._bubbles:
            bubble.set_available_width(self._available_width)

    def add_message(
        self, message: Message, *, defer_updates: bool = False
    ) -> MessageBubble:
        # 新用户消息开启新一轮，恢复自动跟随到底部；AI 流式 chunk 追加气泡时
        # 不重置该状态，否则会覆盖用户在输出期间主动选择的位置。
        if message.role == MessageRole.USER:
            self._auto_follow_stream = True
        bubble = MessageBubble(message)
        self._register_bubble(bubble)
        index = len(self._session_entries)
        at_tail = self._loaded_end == index and self._loaded_start <= index
        self._session_entries.append(
            ("user" if bubble.is_user else "assistant", message)
        )
        self._entry_bubbles[index] = bubble
        if at_tail:
            self._loaded_end = index + 1
        self._bubbles.append(bubble)
        if bubble.is_user:
            self._layout.addWidget(bubble, alignment=Qt.AlignmentFlag.AlignRight)
        else:
            self._layout.addWidget(bubble)
        # Parented and polished now, so QSS frame padding is included in the width.
        bubble.set_available_width(self._available_width)
        if not defer_updates:
            self._refresh_action_targets()
            self._scroll_timer.start(30)
            self._anchor_timer.start(30)
        return bubble

    def _register_bubble(self, bubble: MessageBubble):
        """把气泡操作信号转发到 ChatWidget，并在文本布局后执行受控回底。"""
        bubble.copy_requested.connect(self.copy_message)
        bubble.regenerate_requested.connect(self.regenerate_message)
        bubble.edit_requested.connect(self.edit_message)
        bubble.open_canvas_requested.connect(self.open_canvas_requested)
        bubble.content_rendered.connect(self.scroll_bottom)

    def _refresh_action_targets(self):
        """只让最后一条用户气泡与最后一条 AI 气泡启用操作条。

        「只限最后一轮」：编辑作用于最后一条用户消息，重新生成/复制作用于
        最后一条 AI 回复；更早的气泡不显示操作条，避免改动中间历史。
        """
        last_user = None
        last_ai = None
        for index, (kind, _payload) in enumerate(self._session_entries):
            if kind == "user":
                last_user = index
            else:
                last_ai = index
        last_user_bubble = self._entry_bubbles.get(last_user)
        last_ai_bubble = self._entry_bubbles.get(last_ai)
        for b in self._bubbles:
            b.set_actions_enabled(b is last_user_bubble or b is last_ai_bubble)

    def last_bubble(self) -> MessageBubble | None:
        return self._bubbles[-1] if self._bubbles else None

    def remove_bubble(self, bubble: MessageBubble):
        if bubble in self._bubbles:
            self._bubbles.remove(bubble)
        entry_index = next(
            (index for index, b in self._entry_bubbles.items() if b is bubble),
            None,
        )
        if entry_index is not None:
            self._entry_bubbles.pop(entry_index, None)
            if entry_index == len(self._session_entries) - 1:
                self._session_entries.pop()
                if self._loaded_end > entry_index:
                    self._loaded_end = entry_index
                if self._loaded_start > self._loaded_end:
                    self._loaded_start = self._loaded_end
        index = self._layout.indexOf(bubble)
        if index >= 0:
            self._layout.takeAt(index)
        # Keep the original parent until deferred deletion. Reparenting a
        # visible QWidget to None promotes it to a top-level window briefly.
        bubble.hide()
        bubble.deleteLater()
        self._refresh_action_targets()
        self._rebuild_anchors()

    def refresh_theme(self):
        for bubble in self._bubbles:
            bubble.refresh_theme()

    def _schedule_content_font_resize(self, _size: int) -> None:
        # Let slider drags settle before relaying out the conversation.
        self._font_resize_timer.start()

    def _apply_content_font_size(self) -> None:
        size = cfg.get(cfg.contentFontSize)
        for bubble in self._bubbles:
            bubble.set_content_font_size(size)

    def clear(self):
        self._session_load_generation += 1
        self._session_load_timer.stop()
        self._session_view_timer.stop()
        self._scroll_timer.stop()
        self._anchor_timer.stop()
        self._session_load_entries.clear()
        self._session_load_index = 0
        self._session_load_callback = None
        self._build_queue = []
        self._build_cursor = 0
        self._build_operation = None
        self._view_operation = None
        self._view_anchor_entry = None
        self._restore_anchor = None
        self._suppress_scroll_loading = False
        self._top_load_armed = True
        self._bottom_load_armed = True
        self._last_scroll_value = 0
        self._session_entries = []
        self._loaded_start = 0
        self._loaded_end = 0
        self._remove_bubbles()
        self._layout.setEnabled(True)
        self._inner.setUpdatesEnabled(True)
        self._anchor_rail.set_anchors([], [])
        self._session_loading_cover.hide()

    def _remove_bubbles(self) -> None:
        """Remove old bubbles from the layout before scheduling their deletion."""
        while self._layout.count():
            item = self._layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                # Detaching from the layout is enough. Keep the parent so a
                # rapid session switch cannot create a transient top-level
                # window while deleteLater() is waiting for the event loop.
                widget.hide()
                widget.deleteLater()
        self._bubbles.clear()
        self._entry_bubbles.clear()

    @staticmethod
    def _combined_assistant_message(group: list[Message]) -> Message | None:
        if not group:
            return None
        all_tool_calls = []
        for msg in group:
            all_tool_calls.extend(msg.tool_calls)
        final_content = ""
        for msg in reversed(group):
            if msg.content:
                final_content = msg.content
                break
        # 跳过完全空的组
        if not final_content and not all_tool_calls:
            return None
        return Message(
            id=group[-1].id,
            role=MessageRole.ASSISTANT,
            content=final_content,
            timestamp=group[-1].timestamp,
            tool_calls=all_tool_calls,
        )

    @classmethod
    def _build_session_entries(cls, messages: list[Message]) -> list[tuple[str, Message]]:
        entries: list[tuple[str, Message]] = []
        i = 0
        count = len(messages)
        while i < count:
            msg = messages[i]
            if msg.role in (MessageRole.TOOL, MessageRole.SYSTEM):
                i += 1
                continue
            if msg.role == MessageRole.USER:
                entries.append(("user", msg))
                i += 1
            else:  # ASSISTANT
                group: list[Message] = []
                while i < count and messages[i].role == MessageRole.ASSISTANT:
                    group.append(messages[i])
                    i += 1
                combined = cls._combined_assistant_message(group)
                if combined is not None:
                    entries.append(("assistant", combined))
        return entries

    def load_session(
        self,
        messages: list[Message],
        *,
        on_complete: Callable[[], None] | None = None,
    ) -> None:
        """
        从会话消息重建聊天界面。

        连续的 assistant 消息（多轮工具循环产生）合并为一个气泡：
          - 链中所有消息的工具调用 → 工具卡片
          - 最后一条有文本的消息 → 回复内容

        长会话按窗口分批构建：先建立最新 80 条，滚动到顶部附近再补
        较早的 40 条，避免一次创建全部历史气泡。
        """
        self._session_load_generation += 1
        generation = self._session_load_generation
        self._session_load_timer.stop()
        self._session_view_timer.stop()
        self._scroll_timer.stop()
        self._anchor_timer.stop()
        self._session_load_entries = []
        self._session_load_index = 0
        self._session_load_callback = on_complete
        self._build_queue = []
        self._build_cursor = 0
        self._build_operation = None
        self._view_operation = None
        self._view_anchor_entry = None
        self._restore_anchor = None
        self._suppress_scroll_loading = True
        self._top_load_armed = False
        self._bottom_load_armed = False
        self._last_scroll_value = 0
        self._auto_follow_stream = True
        self._begin_session_view_transition()
        # 批量创建气泡时暂停父布局和内容绘制，避免每个 widget 加入后都
        # 触发一次完整的垂直布局计算。最终呈现前统一恢复并激活布局。
        self._layout.setEnabled(False)
        self._inner.setUpdatesEnabled(False)
        self._remove_bubbles()
        self._anchor_rail.set_anchors([], [])

        self._session_entries = self._build_session_entries(messages)
        total = len(self._session_entries)
        start = max(0, total - self._INITIAL_SESSION_ENTRIES)
        self._loaded_start = start
        self._loaded_end = total
        self._view_operation = "initial"
        self._build_queue = list(range(start, total))
        self._build_cursor = 0
        self._build_operation = "initial"
        # 给鼠标、绘制和窗口事件留出处理机会。零延迟定时器会在多个批次
        # 之间连续占用主线程，快速点击时容易让列表选择事件排在队列后面。
        self._session_load_timer.start(self._SESSION_LOAD_YIELD_MS)

    def _add_entry_bubble(self, index: int, *, prepend: bool = False) -> MessageBubble:
        _kind, payload = self._session_entries[index]
        bubble = MessageBubble(payload)
        self._register_bubble(bubble)
        self._entry_bubbles[index] = bubble
        if prepend:
            self._bubbles.insert(0, bubble)
            if bubble.is_user:
                self._layout.insertWidget(
                    0, bubble, 0, Qt.AlignmentFlag.AlignRight
                )
            else:
                self._layout.insertWidget(0, bubble)
        else:
            self._bubbles.append(bubble)
            if bubble.is_user:
                self._layout.addWidget(bubble, alignment=Qt.AlignmentFlag.AlignRight)
            else:
                self._layout.addWidget(bubble)
        bubble.set_available_width(self._available_width)
        # Widgets inserted while the layout is disabled stay hidden until the
        # next posted show event; show them now so the settle pass can measure
        # their final heights before we restore the viewport anchor.
        bubble.show()
        return bubble

    def _load_session_batch(self) -> None:
        generation = self._session_load_generation
        queue = self._build_queue
        if not queue or self._build_cursor >= len(queue):
            self._finish_build_operation(generation)
            return
        end = min(
            self._build_cursor + self._SESSION_LOAD_BATCH_SIZE,
            len(queue),
        )
        prepend = self._build_operation == "prepend"
        for index in queue[self._build_cursor:end]:
            self._add_entry_bubble(index, prepend=prepend)
        self._build_cursor = end
        if self._build_cursor < len(queue):
            self._session_load_timer.start(self._SESSION_LOAD_YIELD_MS)
            return
        self._finish_build_operation(generation)

    def _finish_build_operation(self, generation: int) -> None:
        operation = self._build_operation
        self._build_queue = []
        self._build_cursor = 0
        if generation != self._session_load_generation:
            return
        if operation in ("initial", "anchor"):
            self._build_operation = None
            self._refresh_action_targets()
            self._session_view_generation = generation
            self._session_view_timer.start(80)
            return
        if operation == "prepend":
            self._finish_prepend_window()
        elif operation == "append":
            self._finish_append_window()

    def _drop_entry_bubble(self, index: int) -> None:
        bubble = self._entry_bubbles.pop(index, None)
        if bubble is None:
            return
        if bubble in self._bubbles:
            self._bubbles.remove(bubble)
        layout_index = self._layout.indexOf(bubble)
        if layout_index >= 0:
            self._layout.takeAt(layout_index)
        bubble.hide()
        bubble.deleteLater()

    def _flush_layout(self) -> None:
        """Force the scroll content to adopt the freshly computed bubble heights.

        ``QLayout.activate()`` alone posts the scroll-area widget resize as a
        LayoutRequest; reading scrollbar ranges or bubble positions before that
        request runs would use stale geometry.
        """
        previous_height = -1
        for _ in range(6):
            self._layout.invalidate()
            self._layout.activate()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            height = self._inner.height()
            if height == previous_height:
                break
            previous_height = height

    def _finalize_window_update(self) -> None:
        self._layout.setEnabled(True)
        self._inner.setUpdatesEnabled(True)
        self._flush_layout()
        sb = self._scroll.verticalScrollBar()
        self._suppress_scroll_loading = False
        self._last_scroll_value = sb.value()
        self._recompute_load_arming(sb.value(), sb.maximum())
        self._refresh_action_targets()
        self._rebuild_anchors()
        self._anchor_rail.refresh()

    def _finish_prepend_window(self) -> None:
        self._build_operation = None
        while self._loaded_end - self._loaded_start > self._MAX_LOADED_SESSION_ENTRIES:
            self._loaded_end -= 1
            self._drop_entry_bubble(self._loaded_end)
        anchor = self._restore_anchor
        self._restore_anchor = None
        self._layout.setEnabled(True)
        self._inner.setUpdatesEnabled(True)
        self._flush_layout()
        self._restore_viewport_anchor(anchor)
        self._finalize_window_update()

    def _finish_append_window(self) -> None:
        self._build_operation = None
        while self._loaded_end - self._loaded_start > self._MAX_LOADED_SESSION_ENTRIES:
            old_start = self._loaded_start
            self._loaded_start += 1
            self._drop_entry_bubble(old_start)
        anchor = self._restore_anchor
        self._restore_anchor = None
        self._layout.setEnabled(True)
        self._inner.setUpdatesEnabled(True)
        self._flush_layout()
        if anchor is not None and anchor[0] in self._entry_bubbles:
            self._restore_viewport_anchor(anchor)
        else:
            sb = self._scroll.verticalScrollBar()
            self._set_scroll_value(sb.maximum())
        self._finalize_window_update()

    def _finish_session_view_update(self) -> None:
        generation = self._session_view_generation
        if generation != self._session_load_generation:
            return
        # 强制激活一次最终布局，让 QTextBrowser 的高度和滚动范围在
        # 遮罩隐藏前稳定下来。
        self._layout.setEnabled(True)
        self._inner.setUpdatesEnabled(True)
        self._flush_layout()
        operation = self._view_operation or "initial"
        target_entry = self._view_anchor_entry
        self._view_operation = None
        self._view_anchor_entry = None
        if operation == "anchor" and target_entry is not None:
            bubble = self._entry_bubbles.get(target_entry)
            if bubble is not None:
                self._pause_auto_follow()
                y = bubble.mapTo(self._inner, QPoint(0, 0)).y()
                self._set_scroll_value(y - 12)
            else:
                self._scroll_bottom()
        else:
            self._scroll_bottom()
        self._rebuild_anchors()
        self._session_loading_cover.hide()
        self._suppress_scroll_loading = False
        sb = self._scroll.verticalScrollBar()
        self._last_scroll_value = sb.value()
        self._recompute_load_arming(sb.value(), sb.maximum())
        self._anchor_rail.refresh()
        callback = self._session_load_callback
        self._session_load_callback = None
        if callback is not None:
            callback()

    # -- 长会话窗口 / 滚动加载 ----------------------------------------------

    def _capture_viewport_anchor(self) -> tuple[int, int] | None:
        sb = self._scroll.verticalScrollBar()
        scroll_top = sb.value()
        for index in range(self._loaded_start, self._loaded_end):
            bubble = self._entry_bubbles.get(index)
            if bubble is None:
                continue
            y = bubble.mapTo(self._inner, QPoint(0, 0)).y()
            height = max(bubble.height(), 1)
            if y + height > scroll_top:
                return index, y - scroll_top
        return None

    def _restore_viewport_anchor(self, anchor: tuple[int, int] | None) -> None:
        if anchor is None:
            return
        entry_index, offset = anchor
        bubble = self._entry_bubbles.get(entry_index)
        if bubble is None:
            return
        y = bubble.mapTo(self._inner, QPoint(0, 0)).y()
        self._set_scroll_value(y - offset)

    def _set_scroll_value(self, target: float) -> None:
        sb = self._scroll.verticalScrollBar()
        value = max(sb.minimum(), min(int(round(target)), sb.maximum()))
        was_suppressed = self._suppress_scroll_loading
        self._suppress_scroll_loading = True
        try:
            self._stop_smooth_scroll_animation()
            sb.setValue(value)
            self._sync_smooth_scroll(value)
        finally:
            self._suppress_scroll_loading = was_suppressed
        self._last_scroll_value = value

    def _recompute_load_arming(self, value: int, maximum: int) -> None:
        self._top_load_armed = value > self._TOP_LOAD_THRESHOLD_PX * 2
        self._bottom_load_armed = (
            maximum - value > self._BOTTOM_LOAD_THRESHOLD_PX * 2
        )

    def _maybe_load_window_near_edges(self, value: int, maximum: int) -> None:
        if (
            self._session_load_timer.isActive()
            or self._session_view_timer.isActive()
            or self._build_operation is not None
        ):
            return
        total = len(self._session_entries)
        if total <= 0:
            return
        top_near = value <= self._TOP_LOAD_THRESHOLD_PX
        bottom_near = maximum - value <= self._BOTTOM_LOAD_THRESHOLD_PX
        if not top_near and not bottom_near:
            self._top_load_armed = True
            self._bottom_load_armed = True
            return
        if (
            top_near
            and self._loaded_start > 0
            and self._top_load_armed
            and value < self._last_scroll_value
        ):
            self._top_load_armed = False
            self._bottom_load_armed = True
            self._request_older_entries()
            return
        if (
            bottom_near
            and self._loaded_end < total
            and self._bottom_load_armed
            and value >= self._last_scroll_value
        ):
            self._bottom_load_armed = False
            self._top_load_armed = True
            self._request_newer_entries()

    def _request_older_entries(self) -> None:
        if (
            self._build_operation is not None
            or self._session_load_timer.isActive()
            or self._session_view_timer.isActive()
        ):
            return
        if self._loaded_start <= 0:
            return
        self._restore_anchor = self._capture_viewport_anchor()
        old_start = self._loaded_start
        new_start = max(0, old_start - self._OLDER_SESSION_PAGE_SIZE)
        self._loaded_start = new_start
        self._build_queue = list(range(old_start - 1, new_start - 1, -1))
        self._build_cursor = 0
        self._build_operation = "prepend"
        self._suppress_scroll_loading = True
        self._layout.setEnabled(False)
        self._inner.setUpdatesEnabled(False)
        self._session_load_timer.start(self._SESSION_LOAD_YIELD_MS)

    def _request_newer_entries(self) -> None:
        if (
            self._build_operation is not None
            or self._session_load_timer.isActive()
            or self._session_view_timer.isActive()
        ):
            return
        total = len(self._session_entries)
        if self._loaded_end >= total:
            return
        self._restore_anchor = self._capture_viewport_anchor()
        old_end = self._loaded_end
        new_end = min(total, old_end + self._OLDER_SESSION_PAGE_SIZE)
        self._loaded_end = new_end
        self._build_queue = list(range(old_end, new_end))
        self._build_cursor = 0
        self._build_operation = "append"
        self._suppress_scroll_loading = True
        self._layout.setEnabled(False)
        self._inner.setUpdatesEnabled(False)
        self._session_load_timer.start(self._SESSION_LOAD_YIELD_MS)

    def _scroll_to_anchor(self, anchor_index: int) -> None:
        anchors = self._anchor_rail.anchors()
        if not (0 <= anchor_index < len(anchors)):
            return
        entry_index = anchors[anchor_index][0]
        bubble = self._entry_bubbles.get(entry_index)
        if bubble is not None and bubble in self._bubbles:
            self._scroll_to_bubble(bubble)
            return
        self._load_anchor_range(entry_index)

    def _load_anchor_range(self, entry_index: int) -> None:
        total = len(self._session_entries)
        if not (0 <= entry_index < total):
            return
        self._session_load_generation += 1
        generation = self._session_load_generation
        self._session_load_timer.stop()
        self._session_view_timer.stop()
        self._scroll_timer.stop()
        self._anchor_timer.stop()
        self._build_queue = []
        self._build_cursor = 0
        self._build_operation = None
        self._view_operation = None
        self._view_anchor_entry = None
        self._restore_anchor = None
        self._session_load_callback = None
        self._suppress_scroll_loading = True
        self._top_load_armed = False
        self._bottom_load_armed = False
        self._begin_session_view_transition()
        self._layout.setEnabled(False)
        self._inner.setUpdatesEnabled(False)
        self._remove_bubbles()
        self._anchor_rail.set_anchors([], [])
        start = entry_index
        end = min(total, start + self._MAX_LOADED_SESSION_ENTRIES)
        self._loaded_start = start
        self._loaded_end = end
        self._build_queue = list(range(start, end))
        self._build_cursor = 0
        self._build_operation = "anchor"
        self._view_operation = "anchor"
        self._view_anchor_entry = entry_index
        self._session_load_timer.start(self._SESSION_LOAD_YIELD_MS)

    def scroll_bottom(self):
        """流式输出请求跟随底部；用户已接管滚动时保持其指定位置。"""
        if self._auto_follow_stream:
            self._scroll_timer.start(30)

    def _compute_anchor_positions(
        self, anchors: list[tuple[object, str]]
    ) -> list[int | None]:
        positions: list[int | None] = []
        for entry_index, _text in anchors:
            bubble = self._entry_bubbles.get(entry_index)
            if bubble is None or bubble not in self._bubbles:
                positions.append(None)
            else:
                positions.append(bubble.mapTo(self._inner, QPoint(0, 0)).y())
        return positions

    def _refresh_anchor_positions(self):
        anchors = self._anchor_rail.anchors()
        if not anchors:
            return
        self._anchor_rail.set_anchor_positions(
            self._compute_anchor_positions(anchors)
        )

    def _rebuild_anchors(self):
        """按会话消息索引刷新所有用户问题的锚点（不持有已卸载气泡引用）。"""
        anchors = [
            (entry_index, getattr(message, "content", "") or "")
            for entry_index, (kind, message) in enumerate(self._session_entries)
            if kind == "user"
        ]
        self._anchor_rail.set_anchors(
            anchors, self._compute_anchor_positions(anchors)
        )
        self._reposition_rail()

    def _scroll_to_bubble(self, bubble: MessageBubble):
        """平滑滚动，使指定气泡顶部对齐视口上沿。"""
        if bubble not in self._bubbles:
            return
        # 侧边问题锚点是用户显式选择的位置，流式输出不得马上拉回底部。
        self._pause_auto_follow()
        target = bubble.mapTo(self._inner, QPoint(0, 0)).y()
        sb = self._scroll.verticalScrollBar()
        # 留出少许上边距，避免紧贴顶部
        value = max(sb.minimum(), min(target - 12, sb.maximum()))
        delegate = getattr(self._scroll, "delegate", None)
        bar = getattr(delegate, "vScrollBar", None)
        if bar is not None:
            bar.scrollTo(value)  # 带动画平滑滚动
        else:
            sb.setValue(value)
            self._sync_smooth_scroll(value)

    def _scroll_bottom(self):
        # 二次检查用于拦住用户操作前已经排队的 30ms 延迟回底任务。
        if not self._auto_follow_stream:
            return
        sb = self._scroll.verticalScrollBar()
        self._stop_smooth_scroll_animation()
        sb.setValue(sb.maximum())
        self._sync_smooth_scroll(sb.maximum())
        self._anchor_rail.refresh()

    def _stop_smooth_scroll_animation(self) -> None:
        """停止会覆盖程序化滚动位置的未完成平滑动画。"""
        delegate = getattr(self._scroll, "delegate", None)
        bar = getattr(delegate, "vScrollBar", None)
        animation = getattr(bar, "ani", None)
        if (
            animation is not None
            and animation.state() == QAbstractAnimation.State.Running
        ):
            animation.stop()

    def _sync_smooth_scroll(self, value: int):
        """同步 qfluentwidgets SmoothScrollBar 的内部累加器。

        SmoothScrollArea 的滚轮走 SmoothScrollBar.scrollValue()，它维护独立的
        __value 累加器作为滚轮真值来源。程序化设置原生 scrollbar 不会更新该累加器，
        导致下次滚轮从陈旧的 __value 起算，出现「滚一格、跳整屏」的大幅跳变。
        每次程序化滚动后用 resetValue() 把累加器对齐到实际位置。
        """
        delegate = getattr(self._scroll, "delegate", None)
        bar = getattr(delegate, "vScrollBar", None)
        if bar is not None:
            bar.resetValue(value)

    def start_typing(self):
        """显示输入指示器并滚动到底部。"""
        self._typing.start()
        self._scroll_timer.start(30)

    def stop_typing(self):
        """隐藏输入指示器。"""
        self._typing.stop()

    # -- 拖放 ---------------------------------------------------

    def dragEnterEvent(self, event):
        """接受包含文件 URL 的拖放事件。"""
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        """处理拖放的文件，解析后附加到聊天。"""
        from app.ui.attachment_intake import attachments_from_mime

        attachments = attachments_from_mime(event.mimeData())
        if attachments:
            self.file_attached.emit(attachments)
            event.acceptProposedAction()
        else:
            event.ignore()
