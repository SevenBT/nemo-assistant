import pytest

from app.desktop import selection_scope
from app.desktop.selection_scope import SELF_APPLICATION, SelectionScope, normalize_scope


def test_normalize_keeps_absolute_executables_and_deduplicates_case_insensitively():
    config = {
        "mode": "invalid",
        "applications": [
            SELF_APPLICATION,
            SELF_APPLICATION,
            "C:/Program Files/Editor/editor.EXE",
            r"\\?\c:\program files\editor\EDITOR.exe",
            r"D:\Portable\editor.exe",
            r"\\server\apps\Tools\..\editor.exe",
            r"\\?\UNC\SERVER\apps\editor.exe",
            r"C:editor.exe",
            r"\editor.exe",
            "editor.exe",
            None,
            r"C:\Program Files\Editor\shortcut.lnk",
        ],
    }

    assert normalize_scope(config) == {
        "mode": "all",
        "applications": [
            SELF_APPLICATION,
            r"C:\Program Files\Editor\editor.EXE",
            r"D:\Portable\editor.exe",
            r"\\server\apps\editor.exe",
        ],
    }


@pytest.mark.parametrize(
    ("mode", "expected"),
    [("only", [True, True, False, False]), ("exclude", [False, False, True, False])],
)
def test_rule_matches_application_path_across_windows(monkeypatch, mode, expected):
    paths = {
        10: r"C:\Program Files\Editor\editor.exe",
        11: r"C:\Program Files\EDITOR\EDITOR.exe",
        12: r"D:\Other\editor.exe",
    }
    monkeypatch.setattr(selection_scope, "_window_pid", lambda hwnd: hwnd + 100)
    monkeypatch.setattr(selection_scope, "_process_executable", lambda pid: paths.get(pid - 100, ""))
    scope = SelectionScope.from_config(
        {"mode": mode, "applications": [r"C:\Program Files\Editor\editor.exe"]}
    )

    assert [scope.allows(hwnd) for hwnd in (10, 11, 12, 13)] == expected


@pytest.mark.parametrize(("mode", "allowed"), [("only", True), ("exclude", False)])
def test_nemo_entry_matches_its_own_windows_without_matching_other_python_apps(
    monkeypatch, mode, allowed,
):
    process_path = r"C:\Python\python.exe"
    monkeypatch.setattr(selection_scope, "_window_pid", lambda hwnd: {
        10: selection_scope.os.getpid(),
        11: selection_scope.os.getpid(),
        12: selection_scope.os.getpid() + 1,
    }[hwnd])
    monkeypatch.setattr(selection_scope, "_process_executable", lambda pid: process_path)
    scope = SelectionScope.from_config({"mode": mode, "applications": [SELF_APPLICATION]})

    assert [scope.allows(hwnd) for hwnd in (10, 11, 12)] == [allowed, allowed, not allowed]


@pytest.mark.parametrize("path", [r"D:\nemo\.venv\Scripts\python.exe", r"C:\Python\python.exe"])
def test_existing_executable_rule_matches_nemo_in_a_windows_venv(monkeypatch, path):
    monkeypatch.setattr(selection_scope.sys, "executable", r"D:\nemo\.venv\Scripts\python.exe")
    monkeypatch.setattr(selection_scope, "_window_pid", lambda hwnd: selection_scope.os.getpid())
    monkeypatch.setattr(selection_scope, "_process_executable", lambda pid: r"C:\Python\python.exe")
    scope = SelectionScope.from_config({"mode": "exclude", "applications": [path]})

    assert not scope.allows(10)


@pytest.mark.parametrize(
    ("config", "expected"),
    [(None, True), ({"mode": "all", "applications": [r"C:\editor.exe"]}, True),
     ({"mode": "only"}, False), ({"mode": "exclude"}, True)],
)
def test_unrestricted_and_empty_scopes_skip_process_lookup(monkeypatch, config, expected):
    def unexpected_lookup(_hwnd):
        pytest.fail("This scope should not query the process")

    monkeypatch.setattr(selection_scope, "_window_pid", unexpected_lookup)

    assert SelectionScope.from_config(config).allows(10) is expected
