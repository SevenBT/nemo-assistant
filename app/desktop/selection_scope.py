"""Application rules and Windows window identification for desktop selection."""

from __future__ import annotations

import ctypes
import ntpath
import os
import sys
from ctypes import wintypes
from dataclasses import dataclass
from typing import TypedDict

SCOPE_MODES = ("all", "only", "exclude")
SELF_APPLICATION = "nemo-assistant"

_GA_ROOT = 2
_GWL_EXSTYLE = -20
_WS_EX_TOOLWINDOW = 0x80
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

_user32 = None
_kernel32 = None
if sys.platform == "win32":
    _user32 = ctypes.WinDLL("user32")
    _kernel32 = ctypes.WinDLL("kernel32")
    _enum_windows_callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    _user32.GetForegroundWindow.argtypes = ()
    _user32.GetForegroundWindow.restype = wintypes.HWND
    _user32.WindowFromPhysicalPoint.argtypes = (wintypes.POINT,)
    _user32.WindowFromPhysicalPoint.restype = wintypes.HWND
    _user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
    _user32.GetAncestor.restype = wintypes.HWND
    _user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    _user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    _user32.EnumWindows.argtypes = (_enum_windows_callback, wintypes.LPARAM)
    _user32.EnumWindows.restype = wintypes.BOOL
    _user32.IsWindowVisible.argtypes = (wintypes.HWND,)
    _user32.IsWindowVisible.restype = wintypes.BOOL
    _user32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
    _user32.GetWindowLongW.restype = wintypes.LONG
    _user32.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
    _user32.GetWindowTextLengthW.restype = ctypes.c_int

    _kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
    )
    _kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _kernel32.CloseHandle.restype = wintypes.BOOL


class ScopeConfig(TypedDict):
    mode: str
    applications: list[str]


def _executable_path(value: object) -> str:
    if not isinstance(value, str) or not value or "\0" in value:
        return ""
    path = ntpath.normpath(value)
    if path[:8].upper() == "\\\\?\\UNC\\":
        path = "\\\\" + path[8:]
    elif path.startswith("\\\\?\\") and path[5:7] == ":\\":
        path = path[4:]
    drive, rest = ntpath.splitdrive(path)
    if drive and rest.startswith("\\") and ntpath.splitext(rest)[1].lower() == ".exe":
        return path
    return ""


def normalize_scope(value: object) -> ScopeConfig:
    if not isinstance(value, dict):
        value = {}
    mode = value.get("mode")
    applications = {}
    paths = value.get("applications")
    if isinstance(paths, list):
        for raw_path in paths:
            path = SELF_APPLICATION if raw_path == SELF_APPLICATION else _executable_path(raw_path)
            if path:
                applications.setdefault(ntpath.normcase(path), path)
    return {
        "mode": mode if mode in SCOPE_MODES else "all",
        "applications": list(applications.values()),
    }


@dataclass(frozen=True)
class SelectionScope:
    mode: str
    applications: frozenset[str]

    @classmethod
    def from_config(cls, value: object) -> SelectionScope:
        scope = normalize_scope(value)
        return cls(scope["mode"], frozenset(map(ntpath.normcase, scope["applications"])))

    def allows(self, hwnd: int) -> bool:
        if self.mode == "all":
            return True
        if not self.applications:
            return self.mode == "exclude"
        pid = _window_pid(hwnd)
        if pid == os.getpid() and self.applications.intersection(
            (SELF_APPLICATION, ntpath.normcase(_executable_path(sys.executable)))
        ):
            listed = True
        else:
            path = _process_executable(pid)
            if not path:
                return False
            listed = ntpath.normcase(path) in self.applications
        return listed if self.mode == "only" else not listed


def foreground_window() -> int:
    if _user32 is None:
        return 0
    return int(_user32.GetForegroundWindow() or 0)


def root_window(hwnd: int) -> int:
    """Find the top-level window through parents, stopping before any owner."""
    if _user32 is None or not hwnd:
        return 0
    return int(_user32.GetAncestor(hwnd, _GA_ROOT) or 0)


def window_at_point(x: int, y: int) -> int:
    """Identify the top-level window at a physical screen point."""
    if _user32 is None:
        return 0
    return root_window(_user32.WindowFromPhysicalPoint(wintypes.POINT(x, y)))


def _window_pid(hwnd: int) -> int:
    if _user32 is None or not hwnd:
        return 0
    pid = wintypes.DWORD()
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def _process_executable(pid: int) -> str:
    if _kernel32 is None or not pid:
        return ""
    process = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not process:
        return ""
    try:
        image = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(image))
        if _kernel32.QueryFullProcessImageNameW(process, 0, image, ctypes.byref(size)):
            return _executable_path(image.value)
        return ""
    finally:
        _kernel32.CloseHandle(process)


def open_applications() -> list[str]:
    """List executables for visible application windows, plus Nemo itself."""
    if _user32 is None:
        return [SELF_APPLICATION]
    applications = {}
    own_pid = os.getpid()

    @_enum_windows_callback
    def visit(hwnd, _lparam):
        if not _user32.IsWindowVisible(hwnd):
            return True
        if _user32.GetWindowLongW(hwnd, _GWL_EXSTYLE) & _WS_EX_TOOLWINDOW:
            return True
        if _user32.GetWindowTextLengthW(hwnd):
            pid = _window_pid(hwnd)
            path = _process_executable(pid) if pid != own_pid else ""
            if path:
                applications.setdefault(ntpath.normcase(path), path)
        return True

    _user32.EnumWindows(visit, 0)
    paths = sorted(applications.values(), key=lambda path: (ntpath.basename(path).casefold(), ntpath.normcase(path)))
    return [SELF_APPLICATION, *paths]
