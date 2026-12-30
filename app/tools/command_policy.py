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
    "echo", "findstr", "git", "rg", "where",
})
_BLOCKED_EXECUTABLES = frozenset({"bash", "cmd", "powershell", "pwsh", "sh", "wsl"})
_SHELL_META = re.compile(r"[|&;<>`\r\n]")
_GIT_READ_ONLY_COMMANDS = frozenset({"branch", "diff", "log", "rev-parse", "show", "status"})
_GIT_BLOCKED_OPTIONS = (
    "-c", "--config", "--config-env", "--exec-path", "--git-dir", "--work-tree",
    "--namespace", "--paginate", "--no-pager", "--receive-pack", "--upload-pack",
    "--ext-diff", "--textconv", "--output",
)
_RG_BLOCKED_OPTIONS = ("--pre", "--pre-glob", "--hostname-bin")
_FINDSTR_BLOCKED_OPTIONS = ("/G:", "/F:")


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
    if _has_path_separator(tokens[0]):
        raise ValueError("absolute executable paths are disabled in restricted mode")
    if executable.endswith(".exe"):
        executable = executable[:-4]
    if executable in _BLOCKED_EXECUTABLES or executable not in _ALLOWED_EXECUTABLES:
        raise ValueError(f"executable is not allowed in restricted mode: {tokens[0]}")

    for token in tokens[1:]:
        _validate_path_token(token, workspace)
        if not token.startswith("-") and (workspace / token).exists():
            _validate_path_token(token, workspace)
    _validate_command_shape(executable, tokens[1:])
    return tokens


def _validate_command_shape(executable: str, arguments: list[str]) -> None:
    if executable == "git":
        if not arguments or arguments[0].startswith("-"):
            raise ValueError("git requires a read-only subcommand in restricted mode")
        if arguments[0] not in _GIT_READ_ONLY_COMMANDS:
            raise ValueError("git subcommand is not allowed in restricted mode")
        if any(
            argument == option or argument.startswith(option + "=")
            for argument in arguments
            for option in _GIT_BLOCKED_OPTIONS
        ):
            raise ValueError("git option is not allowed in restricted mode")
    elif executable == "rg":
        if any(
            argument == option or argument.startswith(option + "=")
            for argument in arguments
            for option in _RG_BLOCKED_OPTIONS
        ):
            raise ValueError("rg preprocessing is not allowed in restricted mode")
    elif executable == "findstr":
        if any(argument.upper().startswith(option) for argument in arguments for option in _FINDSTR_BLOCKED_OPTIONS):
            raise ValueError("findstr file-list options are not allowed in restricted mode")
    elif executable == "where":
        if any(argument.casefold() == "/r" or argument.casefold().startswith("/r:") for argument in arguments):
            raise ValueError("recursive where searches are not allowed in restricted mode")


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


def _has_path_separator(value: str) -> bool:
    return "/" in value or "\\" in value or bool(re.match(r"^[A-Za-z]:", value))
