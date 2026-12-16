"""Tests for built-in tool discovery and registration."""
from __future__ import annotations

from app.tools.base import BuiltinTool
from app.tools.loader import discover_builtin_tools, load_builtin_tools
from app.tools.registry import ToolRegistry


class _Builtin(BuiltinTool):
    @property
    def name(self):
        return "builtin"

    @property
    def description(self):
        return "builtin"

    @property
    def parameters(self):
        return {"type": "object", "properties": {}}

    def execute(self, params):
        return {"status": "success", "data": {}}


class _BrokenBuiltin(_Builtin):
    @classmethod
    def create(cls, ctx):
        raise RuntimeError("broken")


def test_discover_builtin_tools_sorts_and_deduplicates(monkeypatch):
    import app.tools.loader as loader

    class _Package:
        __path__ = []
        __name__ = "app.tools"

    class ZTool(_Builtin):
        pass

    class ATool(_Builtin):
        pass

    class _Module:
        first = ZTool
        duplicate = ZTool
        second = ATool

    monkeypatch.setitem(__import__("sys").modules, "app.tools", _Package())
    monkeypatch.setattr(loader.pkgutil, "iter_modules", lambda _path: [(None, "fake", False)])
    monkeypatch.setattr(loader.importlib, "import_module", lambda *_args: _Module)

    assert [tool.__name__ for tool in discover_builtin_tools()] == ["ATool", "ZTool"]


def test_load_builtin_tools_registers_successes_and_skips_failures(monkeypatch):
    import app.tools.loader as loader

    monkeypatch.setattr(loader, "discover_builtin_tools", lambda: [_Builtin, _BrokenBuiltin])
    registry = ToolRegistry()

    assert load_builtin_tools(object(), registry) == ["builtin"]
    assert registry.get("builtin") is not None
