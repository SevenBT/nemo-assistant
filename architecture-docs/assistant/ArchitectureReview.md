# Architecture Review: assistant

**Date:** 2026-12-29 · **Inputs:** `c4-facts.json`, `review-evidence.json`, `README.md`, `SECURITY.md`, `docs/en/security-model.md`, `docs/design/agent-core-decoupling.md`, `docs/design/agent-loop-refactor.md`, selected application code and tests

## Executive summary

Nemo Assistant 是一个以 PyQt6 为桌面壳、在本地保存会话、笔记、记忆和观测数据的 Windows AI 助手。Agent 核心已经通过协议和桌面适配层与 Qt、工具、存储解耦，取消、检查点和离线评估也有针对性测试。当前最需要先处理的是 SQLite 连接没有启用外键约束、Markdown Vault 与 SQLite 索引缺少可恢复的跨资源提交机制，以及 `exec` 工具把工作目录限制误当成了执行权限边界。随后应把可写数据迁移到用户数据目录，收敛 `MainWindow` 的应用组装职责，并维护一份排除构建产物的手工 C4 模型。

## Goals and quality attributes

- 本地优先的桌面工作流、笔记和会话数据持久化来自 `README.md`。可恢复的数据一致性和迁移安全是由笔记数据库、Markdown Vault、回收站和迁移代码推断出的质量属性。
- 工具执行需要可控的文件、命令、Python、网络和定时任务能力来自 `docs/en/security-model.md`。这里将最小权限、明确确认和可审计性视为安全目标。
- Agent 核心可替换、评估环境与个人桌面数据隔离来自 `docs/design/agent-core-decoupling.md`。这里将变更隔离和可测试性视为架构目标。
- 可在受保护的 Windows 安装目录中稳定启动是基于 Windows 打包方式和桌面应用的用户场景推断出的部署目标，当前文档没有明确声明安装目录必须可写。

## Scope and inputs

本次审查覆盖 `main.py`、`app/agent`、`app/desktop`、`app/config`、`app/tools`、`app/storage`、`app/ui` 的启动、Agent 组装、配置、工具执行和笔记持久化路径，另读了安全模型、Agent 解耦设计、Agent Loop 重构说明、README、CI 工作流和相关测试。

C4 分析器输出位于 `architecture-docs/assistant`。它的状态为 `ok`，但模型是 facts-only，未生成手工 `c4-model.json`。自动结果把 `nemo-eval` 识别为唯一容器，并将仓库内 `artifacts` 和 `drawnix` 中的 URL 计入外部系统，因此只能作为扫描索引，不能作为桌面运行时拓扑的最终描述。

## Overall architecture

应用入口在 `main.py` 中初始化日志、崩溃处理、Qt 应用、配置、OCR、会话、笔记和调度器，再创建 `MainWindow`。桌面窗口继续承担应用组合职责，创建 `TraceStore`、`LLMGateway`、工具上下文、记忆服务和聊天控制器。Agent 核心本身通过 `ModelStream`、`ToolRuntime`、`CheckpointStore` 和 `TraceSink` 协议消费外部能力，桌面工厂负责把文件检查点、工具注册器和观测 Hook 注入核心。

持久化路径同时使用 SQLite、Markdown Vault、会话文件、Trace 数据库和画布文件。笔记的 Markdown 文件承载正文，SQLite 记录可查询索引和桌面状态，`sync_vault` 在启动和查询前重建两者关系。这个方案适合让笔记可被外部编辑器使用，但文件系统写入与 SQLite 提交没有共同事务，恢复规则需要成为显式架构的一部分。

工具在桌面进程内运行，部分工具创建子进程或访问网络。文件工具使用路径解析限制，网页抓取对 DNS 结果和重定向逐跳检查，Python 工具使用最小环境变量和超时。命令工具仍然以当前用户身份调用 `cmd`，工作目录校验只约束 `cwd`，因此这里存在一个比普通工具调用更宽的信任边界。

## Analysis by lens

### Security

SSRF 校验、文件路径解析、Python 子进程环境白名单和高风险工具默认关闭是已有保护。F3 说明命令工具没有把工作区变成操作系统级权限边界，启用工具后模型仍可能通过未命中的命令访问工作区外资源。安全模型明确承认命令执行是强能力，但没有定义命令能力的最小权限实现。F4 的可写目录问题也会影响日志和配置的可用性，可能促使用户以不必要的高权限运行程序。 Security review should prioritize capability boundaries, user consent, and least privilege.

### Data

Markdown Vault 对路径穿越、符号链接、原子写入和文件事务有较好的基础测试。F1 说明 SQLite 表虽然声明了外键级联，连接初始化没有开启外键检查，永久删除路径也只显式清理了部分子表。F2 说明跨文件与数据库的故障恢复仍依赖下一次同步的启发式判断，缺少可查询的未完成操作状态。 Data review should protect ownership, referential integrity, recovery, and migration compatibility.

### Application

Agent 核心的协议边界和独立评估适配已经落地，`tests/test_agent_boundaries.py` 对禁止反向导入和个人数据访问做了检查。F5 说明桌面端的组合根仍集中在一个超过千行的窗口类中，工具、记忆、截图、笔记、聊天和生命周期回调在同一初始化路径上汇合。这个结构保留了功能，但会扩大桌面功能之间的变更影响面。 Application review should preserve the core boundary while reducing desktop composition breadth.

### Infrastructure

CI 已覆盖桌面测试、评估器边界检查、打包检查和 PyInstaller 构建。F4 说明冻结运行时把配置、数据、日志都放在可执行文件旁边，部署到受保护目录时启动写入会失败。F6 说明自动架构产物没有表达桌面应用的真实容器边界，且被仓库内产物 URL 污染，后续维护者容易据此误判依赖和部署结构。 Infrastructure review should connect packaging assumptions, writable locations, and architecture documentation.

## Key findings and action items

### F1: SQLite 外键声明没有形成运行时完整性约束

- **Priority:** Medium — 永久删除和迁移的正常路径可能留下不可见的关联孤儿数据. Referential integrity can drift on normal delete paths.
- **Lens:** Data
- **Evidence:** `app/storage/db_manager.py:27-36`, `app/storage/db_manager.py:89-105`, `app/storage/note_trash_operations.py:99-117`
- **Scenario:** 用户永久删除带标签、附件或便签设置的笔记后，父记录消失而部分关联行仍可能留在数据库中。后续统计、迁移或重新使用数据库时，这些孤儿行会造成数量异常、文件关联错误和持续膨胀。 Users may see stale tags attachments reminder rows after permanent deletion later.
- **Fix:** 在 `DatabaseManager.get_connection` 为每个连接执行 `PRAGMA foreign_keys = ON`，增加现有数据库的孤儿扫描与一次性清理迁移，并用集成测试验证笔记、标签、附件、便签设置和提醒的删除级联。 Enable connection-level foreign keys, scan legacy orphans, and add cascade integration tests.
- **Tradeoff:** 首次升级需要处理历史孤儿记录，清理会删除无法关联到父记录的残留数据，连接初始化也增加一次轻量 PRAGMA 调用。 Upgrade cleanup may delete stale rows.
- **Confidence:** High — SQLite 默认按连接关闭外键检查，代码声明了级联关系却没有启用该设置，永久删除也没有清理所有子表。 SQLite defaults and delete code support this claim.

### F2: Markdown Vault 与 SQLite 索引之间没有可恢复的跨资源提交

- **Priority:** Medium — 文件或数据库在中途失败时会产生重复笔记和索引漂移. Recovery gaps can create duplicate records during ordinary failures.
- **Lens:** Data
- **Evidence:** `app/storage/note_content_operations.py:116-145`, `app/storage/note_vault_sync.py:439-549`, `app/storage/markdown_vault.py:775-789`
- **Scenario:** 创建笔记先提交 SQLite 行，再写入 Markdown 文件，随后更新索引。如果文件已经落盘而索引更新因磁盘或数据库错误失败，异常处理只删除数据库行。下一次同步会把遗留文件当成新文件分配新 ID，用户可能看到重复笔记或失去原有标签和关联。 Users may see duplicate notes after a failed index update and later rescan.
- **Fix:** 明确 Markdown 正文和 SQLite 索引的所有权，增加带操作 ID 的 pending 状态或操作日志，使用临时文件、数据库状态和启动恢复步骤完成创建、移动、删除的一致性闭环。为数据库失败、文件替换失败和进程中断增加故障注入测试。 Add operation journaling, startup recovery, and fault injection tests for every mutation path.
- **Tradeoff:** 需要维护少量恢复元数据和启动修复逻辑，文件系统操作不会获得真正的数据库事务语义，代码与迁移测试的复杂度会上升。 Recovery metadata increases implementation complexity.
- **Confidence:** High — 创建路径的回滚只删除数据库行，同步路径会为没有匹配记录的文件分配新 ID，文件写入本身只保证单文件原子替换。 The create, sync, and atomic write paths show this directly.

### F3: `exec` 工具的工作区限制不是权限隔离

- **Priority:** Medium — 启用命令工具后，提示注入或错误调用可以触达工作区外的用户资源. The current boundary does not constrain command capabilities.
- **Lens:** Security
- **Evidence:** `app/tools/exec_tool.py:78-111`, `app/tools/exec_security.py:12-37`, `tests/test_exec_tool.py:22-50`, `docs/en/security-model.md:16-31`
- **Scenario:** 用户启用 `exec` 后，模型可以提交未命中 deny pattern 的命令，并通过 `cmd /c` 使用绝对路径、环境变量或其他系统工具读取和修改工作区外文件。确认回调只覆盖已识别的字符串，当前工作目录不会阻止命令自身访问更大的用户权限范围。 An enabled model can access files outside the workspace through ordinary commands.
- **Fix:** 将命令能力改为显式允许的命令和参数集合，或者通过低权限受限令牌、Job Object、独立工作目录和资源限制运行命令。保留用户确认作为交互层提示，并把它从主要安全边界降为补充保护。 Use an allowlist or restricted process token with resource limits and bypass tests.
- **Tradeoff:** 通用 shell 的灵活性会下降，用户需要为新的命令增加能力声明或确认，Windows 进程隔离和跨平台实现会增加维护成本。 Shell flexibility decreases and platform maintenance increases.
- **Confidence:** High — 代码只把解析后的目录传给 `subprocess.run` 的 `cwd`，在 Windows 上仍执行任意 `cmd /c` 字符串，deny list 只覆盖有限模式。 The subprocess call and limited deny list establish this behavior.

### F4: 冻结版本把所有可写状态放在可执行文件旁边

- **Priority:** Medium — 受保护目录中的发布版本可能在启动阶段无法创建日志、配置或数据目录. Protected install locations can prevent startup writes.
- **Lens:** Infrastructure
- **Evidence:** `app/config/runtime_paths.py:5-21`, `app/config/config.py:323-343`, `main.py:27-35`, `main.py:94-96`
- **Scenario:** 用户把解压后的程序放入 `Program Files` 或企业只读目录后启动，应用会尝试在 exe 同级创建 `logs`、`config` 和 `data`。目录无写权限时，日志初始化或配置目录初始化会在主窗口建立前失败，用户无法进入设置页迁移路径。 Users can lose startup when the executable directory is read-only.
- **Fix:** 将只读资源路径与用户数据路径分离，冻结版本使用 `%LOCALAPPDATA%\Nemo Assistant` 保存配置、数据库、日志和会话，并在升级时迁移现有 exe 旁数据。打包 CI 增加只读安装目录启动和已有数据迁移测试。 Separate bundle resources from user data and test read-only installation startup.
- **Tradeoff:** 需要一次路径迁移和备份策略，用户会看到数据从发布目录移动到系统用户目录，调试时需要同时处理 bundle 与 data 两类路径。 Migration and backup logic add release complexity.
- **Confidence:** Medium — 代码明确把冻结版本的 `BASE_DIR` 设为 exe 目录并在导入配置模块时创建目录，受保护目录是否是目标安装位置取决于发布和部署方式。 The path code is direct, while deployment location remains an assumption.

### F5: 桌面应用组合职责集中在 `MainWindow`

- **Priority:** Medium — 新增桌面能力会同时扩大窗口初始化、服务生命周期和 UI 控制器的回归范围. The composition root increases change impact across desktop features.
- **Lens:** Application
- **Evidence:** `app/ui/main_window.py:32-77`, `app/ui/main_window.py:96-207`, `app/ui/main_window.py:214-278`, `app/ui/chat_session_controller.py:46-72`
- **Scenario:** 一个新功能若需要模型、工具、存储和 Qt 信号，通常要改动 `MainWindow` 的构造顺序、工具上下文、控制器连接和关闭生命周期。初始化失败或切换视图时，多个互相无关的功能共享同一组合路径，测试也需要构造更大的桌面对象图。 A feature change can break unrelated startup wiring and require broader UI fixtures.
- **Fix:** 引入桌面运行时组合对象，集中创建并关闭 LLM、Trace、工具、记忆、调度器和 Agent 工厂，让 `MainWindow` 只接收页面服务接口和 Qt 交互依赖。先迁移聊天和工具路径，再迁移笔记、截图和画布，保留现有 Agent 核心协议。 Extract runtime composition and migrate services behind narrow page interfaces.
- **Tradeoff:** 需要短期适配层和生命周期回归测试，构造函数依赖会暂时增加，长期可以减少 UI 类的直接应用服务导入。 Temporary adapters and lifecycle tests add migration work.
- **Confidence:** High — `MainWindow` 直接导入并初始化多组应用服务，构造函数同时连接工具、聊天、截图、选择和调度器，聊天控制器还保存多个 UI 和服务对象。 Imports, constructor wiring, and controller fields show this coupling.

### F6: 自动 C4 产物不能作为当前桌面架构的权威模型

- **Priority:** Low — 架构图会误导后续维护者判断运行容器、外部依赖和部署边界. Documentation drift reduces the value of architecture decisions.
- **Lens:** Infrastructure
- **Evidence:** `architecture-docs/assistant/summary.json:24-37`, `architecture-docs/assistant/c4-facts.json:3-40`, `architecture-docs/assistant/c4-facts.json:64-90`
- **Scenario:** 当前报告只描述一个 `nemo-eval` CLI 容器和一个 SQLite 存储，却没有描述 `main.py` 启动的桌面应用。报告还把 `artifacts` 和浏览器扩展构建产物中的 URL 计入外部系统，读者会把测试工具和历史资源误认为生产依赖。 Maintainers may plan against test artifacts instead of the desktop runtime.
- **Fix:** 手工维护 `c4-model.json`，把桌面应用、独立评估器、SQLite、Markdown Vault 和主要供应商调用分别建模，并明确排除 `artifacts`、`drawnix` 构建产物、浏览器 profile 和一次性探针。把模型渲染和事实覆盖检查加入 CI。 Maintain an explicit C4 model with exclusions and automated coverage checks.
- **Tradeoff:** 每次新增运行边界或外部供应商都需要更新模型，收益是架构文档可以承担设计评审和变更影响分析，而不是只反映扫描器命中结果。 Manual model maintenance adds a small documentation burden.
- **Confidence:** High — 自动摘要报告 `facts-only`、容器数量为 1 且外部系统数量为 32，事实中的外部 URL 证据直接来自仓库产物目录。 Summary counts and artifact evidence establish the mismatch.

## Action plan

| Order | Action | Findings | Effort |
|---|---|---|---|
| 1 | 启用 SQLite 外键、清理历史孤儿并补删除级联测试 | F1 | 0.5–1 day |
| 2 | 设计 Vault 与索引的一致性协议，先覆盖创建、移动、删除和启动恢复 | F2 | 2–4 days |
| 3 | 为 `exec` 定义真正的最小权限执行边界并做绕过测试 | F3 | 2–5 days |
| 4 | 分离 bundle 与用户数据路径，补只读目录发布测试 | F4 | 1–2 days |
| 5 | 抽取桌面运行时组合对象，逐功能迁移 `MainWindow` | F5 | 1–2 weeks |
| 6 | 建立手工 C4 模型并把产物目录排除出架构扫描 | F6 | 1–2 days |

## What I inspected and what I did not

我阅读了启动入口、Agent 协议和生命周期、桌面 Agent 工厂、主窗口组装、聊天控制器、配置路径、SQLite schema、笔记 CRUD、Vault 同步和原子文件操作，也检查了命令执行、Python 执行、文件路径、网页抓取的实现与相关测试。自动证据收集器成功运行但得到 0 个信号，因此上述结论来自代码核对和文档对照，不是自动信号的转述。C4 分析状态为 `ok`，但只生成了 facts-only 模型。

本次没有启动完整桌面应用，没有访问真实模型、真实供应商、用户系统钥匙串或生产数据库，没有验证 Windows 受保护目录权限，也没有对进程隔离、崩溃恢复、SQLite 并发锁竞争和真实磁盘故障做运行时测试。CI 工作流只做了静态阅读，没有执行远程 GitHub Actions。评估器和构建产物的业务内容没有逐个审阅，只有在确认它们污染架构扫描时读取了相关路径证据。 Runtime validation, production settings, and real failure injection remain outside this static review.

## Report Metadata

- Generated By: architecture-skills plugin, architecture-review skill
- Generator Version: 3.7.0
- Source: https://github.com/ythalorossy/architecture-skills
Agent 核心的协议边界和独立评估适配已经落地，`tests/test_agent_boundaries.py` 对禁止反向导入和个人数据访问做了检查。F5 说明桌面端的组合根仍集中在一个超过千行的窗口类中，工具、记忆、截图、笔记、聊天和生命周期回调在同一初始化路径上汇合。这个结构保留了功能，但会扩大桌面功能之间的变更影响面。 Application review should preserve the core boundary while reducing desktop composition breadth.
