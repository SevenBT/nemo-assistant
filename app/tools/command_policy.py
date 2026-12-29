"""Command capability policy for the shell execution tool."""

from __future__ import annotations

import os
import re
import shlex
from pathlib import Path

RESTRICTED_MODE = "restricted"
LOCAL_MODE = "local"
EXEC_MODES = (RESTRICTED_MODE, LOCAL_MODE)

_ALLOWED_EXECUTABLES = frozenset({
    "echo", "findstr", "git", "py", "pytest", "python", "python3", "rg", "uv", "where",
})
_BLOCKED_EXECUTABLES = frozenset({"bash", "cmd", "powershell", "pwsh", "sh", "wsl"})
_SHELL_META = re.compile(r"[|&;<>`\r\n]")


def normalize_exec_mode(value: str | None) -> str:
    return LOCAL_MODE if value == LOCAL_MODE else RESTRICTED_MODE


def build_restricted_argv(command: str, workspace: Path) -> list[str]:
    """Parse and validate a command for restricted execution."""
    if _SHELL_META.search(command):
        raise ValueError("shell syntax is disabled in restricted mode")

    try:
        tokens = shlex.split(command, posix=os.name != "nt")
    except ValueError as exc:
        raise ValueError("command quoting is invalid") from exc
    if not tokens:
        raise ValueError("command is empty")

    tokens = [_strip_windows_quotes(token) for token in tokens]
    executable = Path(tokens[0]).name.casefold()
    if executable.endswith(".exe"):
        executable = executable[:-4]
    if executable in _BLOCKED_EXECUTABLES or executable not in _ALLOWED_EXECUTABLES:
        raise ValueError(f"executable is not allowed in restricted mode: {tokens[0]}")

    if executable in {"py", "python", "python3"} and any(
        token in {"-c", "-m"} for token in tokens[1:]
    ):
        raise ValueError("inline and module Python execution are disabled in restricted mode")

    for token in tokens[1:]:
        _validate_path_token(token, workspace)
    return tokens


def _validate_path_token(token: str, workspace: Path) -> None:
    candidate_text = token.split("=", 1)[1] if token.startswith("-") and "=" in token else token
    if not candidate_text or candidate_text.startswith("-"):
        return
    if not (
        Path(candidate_text).is_absolute()
        or candidate_text.startswith(("~", ".."))
        or "/" in candidate_text
        or "\\" in candidate_text
    ):
        return

    candidate = Path(candidate_text).expanduser()
    if not candidate.is_absolute():
        candidate = workspace / candidate
    try:
        candidate.resolve().relative_to(workspace.resolve())
    except ValueError as exc:
        raise ValueError(f"path is outside the workspace: {candidate_text}") from exc


def _strip_windows_quotes(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] == '"':
        return value[1:-1]
    return value
