"""
工具发现与加载 — 基于 pkgutil 的自动注册机制。

本模块实现了"零配置新增工具"的核心能力：
  1. discover_builtin_tools(): 扫描 app/tools/ 包下所有 .py 模块，
     找到继承了 BuiltinTool 的非抽象类
  2. load_builtin_tools(): 对发现的工具类调用 create(ctx) 工厂方法，
     注册到 ToolRegistry
新增内置工具的流程：
  在 app/tools/ 下创建 .py 文件 → 定义继承 BuiltinTool 的类 → 完成。
  loader 会自动发现并注册，无需修改任何其他文件。

跳过的模块（_SKIP_MODULES）：
  基础设施模块（base、schema、context、registry、loader）
  不包含工具实现，扫描时跳过以避免误注册。
"""
from __future__ import annotations

import importlib
import logging
import pkgutil

from app.tools.base import BuiltinTool
from app.tools.context import ToolContext
from app.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)

# 基础设施模块列表 — 这些模块不包含工具实现，扫描时跳过
_SKIP_MODULES = frozenset({
    "base", "schema", "context", "registry", "loader",
    "__init__",
})


def discover_builtin_tools() -> list[type[BuiltinTool]]:
    """
    扫描 app/tools/ 包，自动发现所有 BuiltinTool 子类。

    发现逻辑：
      1. 用 pkgutil.iter_modules 遍历包内所有模块（PyInstaller 6.x 的
         PyiFrozenLoader 同样支持，故源码/打包共用一套逻辑；打包时由
         Nemo_Assistant.spec 的 collect_submodules('app.tools') 确保模块入包）
      2. 跳过基础设施模块和下划线开头的私有模块
      3. 导入模块后遍历其所有属性
      4. 筛选条件：是类 + 是 BuiltinTool 子类 + 不是 BuiltinTool 本身 + 非抽象类
      5. 用 id() 去重（同一个类可能被多次引用）

    Returns:
        按类名排序的工具类列表
    """
    import app.tools as _pkg

    results: list[type[BuiltinTool]] = []
    seen: set[int] = set()  # 用 id 去重，防止同一个类被多个模块引用时重复注册

    for _importer, module_name, _ispkg in pkgutil.iter_modules(_pkg.__path__):
        # 跳过基础设施模块和私有模块
        if module_name in _SKIP_MODULES or module_name.startswith("_"):
            continue
        try:
            module = importlib.import_module(f".{module_name}", _pkg.__name__)
        except Exception:
            logger.exception("Failed to import tool module: %s", module_name)
            continue

        # 遍历模块中的所有属性，找到 BuiltinTool 子类
        for attr_name in dir(module):
            attr = getattr(module, attr_name)
            if (
                isinstance(attr, type)                          # 是类
                and issubclass(attr, BuiltinTool)               # 是 BuiltinTool 子类
                and attr is not BuiltinTool                     # 不是基类本身
                and not getattr(attr, "__abstractmethods__", None)  # 非抽象类
                and id(attr) not in seen                        # 未重复
            ):
                seen.add(id(attr))
                results.append(attr)

    # 按类名排序，保证注册顺序稳定（方便调试和测试）
    results.sort(key=lambda cls: cls.__name__)
    return results


def load_builtin_tools(ctx: ToolContext, registry: ToolRegistry) -> list[str]:
    """
    发现并注册所有内置工具。

    流程：
      1. 调用 discover_builtin_tools() 获取所有工具类
      2. 对每个类调用 create(ctx) 工厂方法创建实例
      3. 将实例注册到 registry

    Args:
        ctx: 统一上下文容器，传递给每个工具的 create() 方法
        registry: 工具注册中心

    Returns:
        成功注册的工具名称列表
    """
    registered: list[str] = []
    for tool_cls in discover_builtin_tools():
        try:
            tool = tool_cls.create(ctx)
            registry.register(tool)
            registered.append(tool.name)
        except Exception:
            logger.exception("Failed to create tool: %s", tool_cls.__name__)
    logger.info("Loaded %d builtin tools: %s", len(registered), ", ".join(sorted(registered)))
    return registered
