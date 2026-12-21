from types import SimpleNamespace

import pytest

from app.ui import style


@pytest.mark.parametrize(
    ("rounded", "expected_preference"),
    ((True, 2), (False, 1)),
)
def test_windows_corner_preference_uses_system_rounding(
    monkeypatch,
    rounded: bool,
    expected_preference: int,
):
    calls = []

    def set_attribute(hwnd, attribute, value, size):
        calls.append(
            (
                hwnd,
                attribute,
                style.ctypes.cast(value, style.ctypes.POINTER(style.ctypes.c_int)).contents.value,
                size,
            )
        )
        return 0

    monkeypatch.setattr(style.sys, "platform", "win32")
    monkeypatch.setattr(
        style.ctypes,
        "windll",
        SimpleNamespace(dwmapi=SimpleNamespace(DwmSetWindowAttribute=set_attribute)),
        raising=False,
    )

    applied = style.set_window_corner_preference(SimpleNamespace(winId=lambda: 123), rounded)

    assert applied
    assert calls == [(123, 33, expected_preference, style.ctypes.sizeof(style.ctypes.c_int))]


def test_windows_corner_preference_is_ignored_off_windows(monkeypatch):
    monkeypatch.setattr(style.sys, "platform", "linux")

    assert not style.set_window_corner_preference(
        SimpleNamespace(winId=lambda: 123),
        rounded=True,
    )
