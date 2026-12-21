"""
全局热键管理器。

使用 keyboard 库注册系统级热键，回调通过 PyQt6 信号自动
从 keyboard hook 线程 marshal 回 Qt 主线程。
"""
import ctypes
import logging
import sys
import time
from collections.abc import Callable

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

logger = logging.getLogger(__name__)

try:
    import keyboard as _kb
    _KB_OK = True
except ImportError:
    _KB_OK = False

from app.desktop.hotkey_actions import get_hotkey_actions, normalize_combo, read_hotkeys
from app.desktop.selection_scope import foreground_window

_get_async_key_state = ctypes.windll.user32.GetAsyncKeyState if sys.platform == "win32" else None
_map_virtual_key = ctypes.windll.user32.MapVirtualKeyW if sys.platform == "win32" else None
_MAPVK_VSC_TO_VK_EX = 3
_USE_DIRECT_HOTKEY_HOOK = sys.platform == "win32" and _get_async_key_state is not None
_MODIFIER_VKS = {
    "ctrl": (0x11,),     # VK_CONTROL
    "alt": (0x12,),      # VK_MENU
    "shift": (0x10,),    # VK_SHIFT
    "win": (0x5B, 0x5C),  # VK_LWIN, VK_RWIN
}


def _physical_modifiers() -> set[str] | None:
    """Return modifiers physically held on Windows, or None if unavailable."""
    if _get_async_key_state is None:
        return None

    try:
        return {
            name
            for name, virtual_keys in _MODIFIER_VKS.items()
            if any(_get_async_key_state(vk) & 0x8000 for vk in virtual_keys)
        }
    except Exception:
        logger.debug("Could not read physical modifier state", exc_info=True)
        return None


def _main_key_virtual_keys(key: str) -> tuple[int, ...]:
    """Map a keyboard-library key name to Windows virtual-key candidates."""
    if _map_virtual_key is None or not _KB_OK:
        return ()

    try:
        scan_codes = _kb.key_to_scan_codes(key, error_if_missing=False)
        return tuple(
            sorted(
                {
                    virtual_key
                    for scan_code in scan_codes
                    if (virtual_key := _map_virtual_key(scan_code, _MAPVK_VSC_TO_VK_EX))
                }
            )
        )
    except Exception:
        logger.debug("Could not map shortcut key %s to a Windows key", key, exc_info=True)
        return ()


class HotkeyManager(QObject):
    """全局热键管理器，注册/注销热键并通过信号通知 UI。"""

    screenshot_triggered    = pyqtSignal()
    new_note_triggered      = pyqtSignal()
    toggle_window_triggered = pyqtSignal()
    quick_ask_triggered     = pyqtSignal()
    selection_triggered     = pyqtSignal()
    selection_action_triggered = pyqtSignal(str, object)
    action_triggered = pyqtSignal(str)
    paused_changed = pyqtSignal(bool)
    _requested = pyqtSignal(str, int, object)

    _SIGNAL_MAP = {
        "screenshot":    "screenshot_triggered",
        "new_note":      "new_note_triggered",
        "toggle_window": "toggle_window_triggered",
        "quick_ask":     "quick_ask_triggered",
        "selection":     "selection_triggered",
    }

    def __init__(self, parent=None):
        super().__init__(parent)
        # 最近一次 _register_all 中注册失败的 action 列表（供 UI 反馈）。
        self.failed_actions: list[str] = []
        self._handles = []
        self._direct_hook = None
        self._direct_bindings: list[
            tuple[str, frozenset[int], frozenset[str], Callable[[], None]]
        ] = []
        self._main_keys_by_scan: dict[int, set[str]] = {}
        self._main_key_virtual_keys: dict[str, tuple[int, ...]] = {}
        self._release_handles = {}
        self._held_keys: set[str] = set()
        self._running = False
        self._suspended: set[str] = set()
        self._paused = False
        self._generation = 0
        self._waiting_for_release = False
        self._release_timer = QTimer(self)
        self._release_timer.setInterval(25)
        self._release_timer.timeout.connect(self._resume_when_released)
        self._last_trigger: dict[str, float] = {}
        self._requested.connect(self._dispatch)

    @property
    def paused(self):
        return self._paused

    def set_paused(self, paused: bool):
        if paused == self._paused:
            return
        self._paused = paused
        self.reload()
        self.paused_changed.emit(paused)

    def suspend(self, reason: str):
        self._suspended.add(reason)
        self.reload()

    def resume(self, reason: str):
        suspended = reason in self._suspended
        self._suspended.discard(reason)
        if suspended and not self._suspended and self._running:
            # QShortcut activates on key-down. Do not let its later key-up fire
            # a global action bound to the same combination after capture closes.
            self._waiting_for_release = True
            self._release_timer.start()
            self._resume_when_released()
        else:
            self.reload()

    def _resume_when_released(self):
        modifiers = _physical_modifiers()
        if modifiers is not None:
            if modifiers:
                return
        elif _KB_OK:
            try:
                if any(_kb.is_pressed(key) for key in ("ctrl", "alt", "shift", "win")):
                    return
            except Exception:
                logger.debug("Could not check modifier release", exc_info=True)
        self._release_timer.stop()
        self._waiting_for_release = False
        self.reload()

    # ------------------------------------------------------------------ 公开接口
    def start(self):
        """启动热键监听，注册所有已配置的热键。"""
        self._running = True
        self.reload()

    def reload(self):
        """重新注册所有热键 — 配置变更或截图结束后调用。"""
        self._unhook()
        if _KB_OK and self._running and not self._suspended and not self._waiting_for_release:
            self._register_all()

    def stop(self):
        """注销所有热键（截图模式或应用退出时调用）。"""
        self._running = False
        self._release_timer.stop()
        self._waiting_for_release = False
        self._unhook()

        for handle in self._release_handles.values():
            try:
                _kb.unhook(handle)
            except Exception:
                logger.debug("Failed to unregister key release listener", exc_info=True)
        self._release_handles.clear()
        self._held_keys.clear()
        self._main_keys_by_scan.clear()
        self._main_key_virtual_keys.clear()

    # ------------------------------------------------------------------ 内部实现
    def _unhook(self):
        self._generation += 1
        for handle in self._handles:
            try:
                _kb.remove_hotkey(handle)
            except Exception:
                logger.debug("Failed to unregister owned hotkey", exc_info=True)
        self._handles.clear()
        if self._direct_hook is not None:
            try:
                _kb.unhook(self._direct_hook)
            except Exception:
                logger.debug("Failed to unregister direct keyboard hook", exc_info=True)
            self._direct_hook = None
        self._direct_bindings.clear()

    def _register_all(self):
        hotkeys = read_hotkeys()
        self.failed_actions = []
        registered = set()
        generation = self._generation
        for action in get_hotkey_actions():
            if action.scope == "screenshot" or (self._paused and action.id != "system:pause"):
                continue
            combo = normalize_combo(hotkeys.get(action.id, ""))
            if not combo:
                continue
            callback = lambda key=action.id, epoch=generation: self._request_action(key, epoch)
            if combo in registered or not self._safe_add(combo, callback):
                self.failed_actions.append(action.id)
            else:
                registered.add(combo)

    def _refresh_held_keys(self):
        """Discard keys whose release event was lost while keyboard replayed input."""
        if _get_async_key_state is None:
            return
        for key in tuple(self._held_keys):
            virtual_keys = self._main_key_virtual_keys.get(key, ())
            try:
                if virtual_keys and not any(
                    _get_async_key_state(vk) & 0x8000 for vk in virtual_keys
                ):
                    self._held_keys.discard(key)
            except Exception:
                logger.debug("Could not refresh held key state", exc_info=True)

    def _on_direct_key_event(self, event) -> bool:
        """Match Windows hotkeys before keyboard queues and processes the event."""
        self._refresh_held_keys()
        scan_code = event.scan_code
        if event.event_type == "up":
            for key in self._main_keys_by_scan.get(scan_code, ()):
                self._held_keys.discard(key)
            return True
        if event.event_type != "down":
            return True

        for key, scan_codes, expected_modifiers, callback in self._direct_bindings:
            if scan_code not in scan_codes or key in self._held_keys:
                continue
            if _physical_modifiers() != expected_modifiers:
                continue
            self._held_keys.add(key)
            callback()
        return True

    def _request_action(self, action: str, generation: int):
        # Capture the selection source at key-down, before queueing to Qt.
        source = foreground_window() if action == "selection" or action.startswith("selection:") else None
        self._requested.emit(action, generation, source)

    def _dispatch(self, action: str, generation: int, source: int | None):
        if (generation != self._generation or not self._running or self._suspended
                or self._waiting_for_release
                or (self._paused and action != "system:pause")):
            return
        now = time.monotonic()
        if now - self._last_trigger.get(action, 0) < 0.25:
            return
        self._last_trigger[action] = now
        if source is not None:
            self.selection_action_triggered.emit(action, source)
        self.action_triggered.emit(action)
        if action in self._SIGNAL_MAP:
            getattr(self, self._SIGNAL_MAP[action]).emit()

    def _safe_add(self, combo: str, callback) -> bool:
        """注册单个热键，成功返回 True，失败记日志并返回 False。"""
        try:
            # keyboard uses commas to separate sequences; the comma key needs
            # its named form, whereas Qt/config use the literal character.
            parts = combo.split("+")
            backend_combo = "+".join("comma" if part == "," else part for part in parts)
            expected_modifiers = {part for part in parts if part in _MODIFIER_VKS}
            key = backend_combo.split("+")[-1]
            main_key_virtual_keys = _main_key_virtual_keys(key)

            if _USE_DIRECT_HOTKEY_HOOK:
                scan_codes = frozenset(
                    _kb.key_to_scan_codes(key, error_if_missing=False)
                )
                if not scan_codes:
                    raise ValueError(f"No scan codes found for key {key!r}")
                if self._direct_hook is None:
                    self._direct_hook = _kb.hook(
                        self._on_direct_key_event, suppress=True
                    )
                self._direct_bindings.append(
                    (key, scan_codes, frozenset(expected_modifiers), callback)
                )
                self._main_key_virtual_keys[key] = main_key_virtual_keys
                for scan in scan_codes:
                    self._main_keys_by_scan.setdefault(scan, set()).add(key)
                return True

            if key not in self._release_handles:
                # Keep release listeners and held state across reloads: pause
                # toggles re-register hotkeys while their keys are still down.
                self._release_handles[key] = _kb.on_release_key(
                    key, lambda event, key=key: self._held_keys.discard(key), suppress=False
                )

            def once_per_press():
                if key in self._held_keys:
                    return
                self._held_keys.add(key)
                callback()

            # keyboard 0.13.5 can silently skip release-triggered callbacks on
            # Windows. Trigger on key-down so registered global hotkeys fire.
            handle = _kb.add_hotkey(backend_combo, once_per_press, suppress=False, trigger_on_release=False)
            self._handles.append(handle)
            return True
        except Exception:
            logger.warning(
                "HotkeyManager: 注册热键 '%s' 失败", combo, exc_info=True
            )
            return False
