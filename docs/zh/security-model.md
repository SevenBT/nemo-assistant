# 安全模型

> [English](../en/security-model.md)

Nemo Assistant 以本地优先为原则，但它仍可在用户机器上执行有能力的操作。本文档描述面向贡献者与维护者的预期安全边界。

## 信任边界

- 用户的笔记、记忆、会话、trace、截图和配置都保存在本地 `data/` 和 `config/` 目录下。
- 服务商 API Key 与搜索 API Key 通过操作系统 keyring 存储。
- 内置工具运行在本地桌面应用进程内，除非某个工具显式创建了子进程。
- 应用只加载随应用分发的内置工具，不加载用户自定义脚本。

## 已移除的自定义工具能力

Nemo 已停止支持用户自定义脚本工具和 AI 生成工具。相关加载、执行、构建、审核、安装、编辑与测试代码已从应用中移除。旧版安全设计见 [`workshop-advanced-generation-design`](../design/workshop-advanced-generation-design.md)，仅作历史记录，不代表当前能力。

## 策略元数据

以下策略适用于当前内置工具运行路径。

| Policy ID | Value |
| --- | --- |
| disabled_tool_execution_gate | true |

## 危险能力

以下几类工具需要格外小心：

- 文件读取与写入。
- Shell 命令执行。
- Python 代码执行。
- 剪贴板读／写。
- 网页抓取与搜索。
- 定时任务与提醒。
- 笔记与记忆的变更。

高风险工具在示例配置中应默认关闭；用户可在 **设置 → 工具** 中按需启用。

## 当前默认值

`config/app_config.example.json` 默认关闭风险最高的工具状态：

- `exec`
- `run_python`
- `save_file`

需要 API Key 的搜索服务商会把 Key 存入 keyring；若配置的 Key 缺失，网页搜索会回退到 DuckDuckGo。当选择 Keenable 时，查询会发送给 Keenable，并按其默认数据政策记录（无论是否使用密钥）；仅企业零数据保留协议例外（https://docs.keenable.ai/data-privacy）。WebRouter 无需 Key：它以 `use_environment=False` 创建，不会从环境变量读取任何服务商的 API Key，查询会发送给它依次尝试的免密钥服务商，并适用各服务商的条款。

## 贡献者检查清单

新增或修改工具时：

- 通过共享的辅助函数校验文件路径，而不是手写字符串检查。
- 用显式超时约束网络请求。
- 从 trace 和日志中脱敏 Key、token、密码和 authorization 请求头。
- 避免把父进程的完整环境变量传给子进程工具。
- 尽量使用只读工具；在工具描述中清晰标注会产生变更的操作。
- 在相关时，为路径遍历、SSRF、命令执行和密钥脱敏补充测试。

## 发布检查清单

发布二进制之前：

- 运行测试套件。
- 运行 `python scripts/check_repo.py`。
- 从干净的 `dist/` 目录执行一次 PyInstaller 打包。
- 审查打包的依赖许可证。
- 检查打包产物不包含本地 `config/`、`data/`、日志、缓存或 API Key。
