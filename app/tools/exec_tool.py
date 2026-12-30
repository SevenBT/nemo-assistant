"""Shell command execution with restricted and local modes.

Restricted mode uses a small read-only command allowlist, a sanitized child
environment, workspace path checks, timeout handling, and output truncation.
Local mode retains the user's full shell and current process permissions.
"""
from __future__ import annotations

import subprocess
import sys
import os
import shutil
from pathlib import Path
from typing import Any, Callable, TYPE_CHECKING

from app.tools.base import BuiltinTool
from app.tools.schema import Int, Str, tool_params
from app.tools._path_utils import resolve_safe
from app.tools.command_policy import LOCAL_MODE, build_restricted_argv, normalize_exec_mode
from app.tools.exec_security import is_dangerous_command
from app.i18n import t

if TYPE_CHECKING:
    from app.tools.context import ToolContext

_DEFAULT_TIMEOUT = 60
_MAX_TIMEOUT = 300
_MAX_OUTPUT = 32_000  # stdout/stderr 各最大字符数
_SAFE_ENV_KEYS_WINDOWS = (
    "SYSTEMROOT", "COMSPEC", "TEMP", "TMP", "PATH", "PATHEXT",
    "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432",
    "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
)
_SAFE_ENV_KEYS_UNIX = ("HOME", "LANG", "LC_ALL", "TERM", "PATH", "TMPDIR")


class ExecTool(BuiltinTool):
    """在工作目录内执行 shell 命令。"""

    def __init__(
        self,
        workspace: Path,
        confirm_action: Callable[[str, str], bool] | None = None,
        exec_mode: str = "restricted",
        exec_require_confirmation: bool = True,
    ):
        self._workspace = workspace.resolve()
        self._confirm_action = confirm_action
        self._exec_mode = normalize_exec_mode(exec_mode)
        self._exec_require_confirmation = exec_require_confirmation

    @classmethod
    def create(cls, ctx: "ToolContext") -> "ExecTool":
        return cls(
            workspace=ctx.workspace,
            confirm_action=getattr(ctx, "confirm_action", None),
            exec_mode=getattr(ctx, "exec_mode", "restricted"),
            exec_require_confirmation=getattr(ctx, "exec_require_confirmation", True),
        )

    @property
    def name(self) -> str:
        return "exec"

    @property
    def description(self) -> str:
        return t("tool.exec.description")

    @property
    def parameters(self) -> dict[str, Any]:
        return tool_params(
            "command",
            command=Str(t("tool.exec.param.command")),
            working_dir=Str(t("tool.exec.param.working_dir")),
            timeout=Int(t("tool.exec.param.timeout"), maximum=_MAX_TIMEOUT),
        )

    @property
    def read_only(self) -> bool:
        return False

    @property
    def retry_safe(self) -> bool:
        return False

    def execute(self, params: dict[str, Any]) -> dict[str, Any]:
        command = params.get("command", "").strip()
        working_dir_str = params.get("working_dir", ".")
        timeout = min(params.get("timeout", _DEFAULT_TIMEOUT), _MAX_TIMEOUT)

        if not command:
            return {"status": "error", "data": {"message": t("tool.exec.msg.command_empty")}}

        # 路径校验
        cwd, err = resolve_safe(working_dir_str, self._workspace)
        if err:
            return {"status": "error", "data": {"message": err}}
        if not cwd.exists() or not cwd.is_dir():
            return {"status": "error", "data": {"message": t("tool.exec.msg.working_dir_not_found", path=working_dir_str)}}

        dangerous, pattern = is_dangerous_command(command)
        if dangerous and self._exec_mode != LOCAL_MODE:
            if not self._confirm_action:
                return {"status": "error", "data": {"message": t("tool.exec.msg.dangerous_blocked", pattern=pattern)}}
            if not self._confirm_action(t("tool.exec.msg.confirm_title"), t("tool.exec.msg.confirm_body", command=command)):
                return {"status": "error", "data": {"message": t("tool.exec.msg.user_cancelled")}}

        restricted_args = None
        if self._exec_mode == LOCAL_MODE:
            if self._exec_require_confirmation:
                if not self._confirm_action:
                    return {"status": "error", "data": {"message": t("tool.exec.msg.local_mode_disabled")}}
                if not self._confirm_action(
                    t("tool.exec.msg.confirm_title"),
                    t("tool.exec.msg.local_mode_confirm_body", command=command),
                ):
                    return {"status": "error", "data": {"message": t("tool.exec.msg.user_cancelled")}}
        else:
            try:
                restricted_args = build_restricted_argv(command, cwd)
            except ValueError as exc:
                return {
                    "status": "error",
                    "data": {"message": t("tool.exec.msg.restricted_blocked", reason=str(exc))},
                }

            executable_path = _resolve_restricted_executable(restricted_args[0], self._workspace)
            if executable_path is None:
                return {
                    "status": "error",
                    "data": {"message": t("tool.exec.msg.restricted_blocked", reason="executable is not available")},
                }
            restricted_args[0] = executable_path

        # 执行
        # Windows 用 cmd，其他用 bash
        if self._exec_mode == LOCAL_MODE and sys.platform == "win32":
            args = ["cmd", "/d", "/s", "/c", command]
            shell = False
        elif self._exec_mode == LOCAL_MODE:
            args = command
            shell = True
        elif restricted_args[0].casefold() == "echo":
            return {
                "status": "success",
                "data": {
                    "stdout": " ".join(restricted_args[1:]) + "\n",
                    "stderr": "",
                    "return_code": 0,
                    "stdout_truncated": False,
                    "stderr_truncated": False,
                },
            }
        else:
            args = restricted_args
            shell = False

        try:
            result = subprocess.run(
                args,
                shell=shell,
                capture_output=True,
                text=True,
                timeout=timeout,
                cwd=str(cwd),
                encoding="utf-8",
                errors="replace",
                env=_build_restricted_env() if self._exec_mode != LOCAL_MODE else None,
            )
        except subprocess.TimeoutExpired:
            return {
                "status": "error",
                "data": {"message": t("tool.exec.msg.timeout", timeout=timeout), "timed_out": True},
            }
        except OSError as e:
            return {"status": "error", "data": {"message": t("tool.exec.msg.exec_failed", error=e)}}

        stdout = result.stdout[:_MAX_OUTPUT] if result.stdout else ""
        stderr = result.stderr[:_MAX_OUTPUT] if result.stderr else ""
        stdout_truncated = len(result.stdout) > _MAX_OUTPUT if result.stdout else False
        stderr_truncated = len(result.stderr) > _MAX_OUTPUT if result.stderr else False

        return {
            "status": "success",
            "data": {
                "stdout": stdout,
                "stderr": stderr,
                "return_code": result.returncode,
                "stdout_truncated": stdout_truncated,
                "stderr_truncated": stderr_truncated,
            },
        }


def _resolve_restricted_executable(executable: str, workspace: Path) -> str | None:
    """Resolve allowlisted binaries without allowing workspace shadowing."""
    if executable.casefold() == "echo":
        return executable
    resolved = shutil.which(executable, path=os.environ.get("PATH", ""))
    if not resolved:
        return None
    try:
        if Path(resolved).resolve().is_relative_to(workspace.resolve()):
            return None
    except (OSError, ValueError):
        return None
    return resolved


def _build_restricted_env() -> dict[str, str]:
    keys = _SAFE_ENV_KEYS_WINDOWS if sys.platform == "win32" else _SAFE_ENV_KEYS_UNIX
    env = {key: os.environ[key] for key in keys if key in os.environ}
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["GIT_PAGER"] = "cat"
    if sys.platform == "win32" and "SYSTEMROOT" not in env:
        env["SYSTEMROOT"] = r"C:\Windows"
    return env
