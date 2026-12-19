# Nemo Canvas 自然语言编辑交互设计

- 状态为核心交互和 AI 工具已实现，Windows 冻结版验收与发布加固仍在进行
- 日期为 2026-12-19
- 适用工作树为 `codex/drawnix-canvas-plan`

## 1. 文档目的

本文为 Nemo Canvas 定义自然语言生成、局部编辑、整图布局和画布状态同步方案。目标是在保留 Drawnix/Plait 编辑器及本地作品模型的基础上，重构模型与画布之间的操作协议。

本文记录与维护者确认的产品规则、当前实现状态和剩余验证事项。第 13 节标明各阶段进度。核心 AI 交互已实现，冻结版 Windows 应用的完整验收尚未完成。

本文中的新决策更新 AI 操作范围、上下文和调用流程的描述。它覆盖现有模块计划中“默认只将选区发给模型”“操作 ID 仅来自该上下文”以及无选区时固定询问编辑范围等旧设计。模块计划的其他主题仍按各自状态为准。[现有模块计划](drawnix-canvas-module-plan.zh-CN.md)

全局工具的核心集、能力目录和按需加载机制遵循[全局工具注入与按需发现设计](tool-injection-design.zh-CN.md)。本文补充 Canvas 编辑器和普通聊天各自可加载的 Canvas 工具范围。

## 2. 设计结论

Canvas 使用 Nemo 已有的 AgentLoop 和 LLMGateway，通过原生模型工具调用完成生成和编辑。Canvas 编辑器对话自动获得完整 Canvas 编辑工具组。新聊天通过简短目录发现 Canvas 新建能力，首次加载后可在同一会话直接调用。已有画布的读取和修改由编辑器提供。

创建新图时，模型通过 Markdown 大纲或 Mermaid 图定义表达图的语义结构。Drawnix 转换器负责生成 Plait 元素并给出初始布局，AgentLoop 再让模型根据实际画布状态做一次布局细调。新建图不调用 ELK，ELK 只用于用户显式触发的已有画布整图重排。

普通编辑请求直接由模型按 ID 提交节点和连线操作。模型可以调整位置、尺寸、文字、样式、连接关系和标签。局部编辑不调用 ELK。

已有画布的整图布局由编辑器上的专用按钮启动。按钮先对整张画布执行 ELK 粗排，再由 AgentLoop 根据粗排后的位置进行 AI 细调。有选区时仍处理整张画布，选区不改变按钮的范围。若细调失败，保留有效的 ELK 结果并允许用户撤销。

Markdown 思维导图和 Mermaid 流程图会替换当前页内容。图库结构化图表默认追加，用户明确要求重画时可替换。AI 操作直接应用，不增加逐项确认。用户可以通过画布撤销和重做恢复历史状态。

模型上下文采用 Next AI Draw.io 的状态同步思路。画布状态与模型已知状态相同则发送简短的未变化标记。状态不一致时发送当前页快照。选区用于提示模型关注目标，不构成硬性写权限边界。大图通过 Canvas 工具按需分页读取。

## 3. 当前实现基线

### 3.1 画布和宿主

当前分支将 Drawnix 静态前端装入 PyQt WebEngine。前端以 Plait 元素数组表示画布内容，Python 宿主通过 QWebChannel 传递快照、选区、操作和回执。作品以本地 JSON 文档保存元素、视口、主题及每画布对话。[CanvasDocument](../../app/storage/canvas_store.py) · [画布宿主与消息桥](../../app/ui/canvas_window.py) · [Drawnix 适配器](../../resources/drawnix-adapter/nemo-canvas.tsx)

主画布快照只有一个元素集合、视口和主题。Plait 元素按类型包含稳定 ID、几何、文字、样式、连接端点和嵌套子元素。模型不能直接把 draw.io XML 当成该格式应用。

### 3.2 改造前的 Canvas AI 基线

本次 AgentLoop 改造前，CanvasAIWorker 直接调用 LLMGateway，并设置 tools=None。模型须在普通文本中返回 JSON，Python 校验后经桥接交给前端。前端使用 Plait 变换和历史批次应用操作。该 worker 已由下文所述的 Canvas AgentLoop 替代。

旧协议允许的操作包括 Markdown 思维导图、Mermaid 流程图、添加文本和形状，以及按 ID 更新文字、移动、改样式、删除和添加思维导图子节点。该协议没有完整的既有连线增删改操作，也不能调整既有节点尺寸。

本次改造解决了以下旧协议问题：

- Python 和 TypeScript 的形状白名单不一致。
- “空操作但声称已修改”的检查依赖英文动词。
- 应用层操作失败只回显给用户，没有成为模型可处理的工具结果。
- 无选区时只靠当前整图操作提示决定编辑范围，设计文档与实际提示范围不一致。
- 当前上下文最多 200,000 字符和 2,000 个元素 ID，超限后直接拒绝，没有按需读取。

### 3.3 Nemo Agent 扩展点

普通聊天使用 `ScopedRegistryToolRuntime` 提供核心工具、简短能力目录和 `load_toolset`。加载成功后，AgentLoop 在后续模型请求中加入完整工具定义。已加载工具 ID 随聊天会话保存，并在后续消息和重新打开会话时按当前权限恢复。Canvas 编辑器使用独立的 `CanvasToolRuntime`，直接提供完整 Canvas 工具组。普通聊天仅可加载新建 Canvas 文档的工具，不能读取或修改已有画布。[AgentLoop](../../app/agent/agent_loop.py) · [BuiltinTool](../../app/tools/base.py) · [Agent 工具适配器](../../app/adapters/agent/tools.py)

AgentThread 在 QThread 中运行 Agent。Plait Board 和 QWidget 由 WebView/UI 线程拥有。Canvas 工具执行层必须通过线程安全消息桥请求 UI 线程修改画布，不能从 Agent worker 直接调用 Qt 或 Plait 对象。[AgentThread](../../app/desktop/agent_thread.py)

## 4. 开源方案比较

| 项目 | 上下文与工具协议 | 对 Nemo 的启发 |
| --- | --- | --- |
| [Next AI Draw.io](https://github.com/DayuanJiang/next-ai-draw-io) | 将当前页状态和选区 ID、标签交给模型。状态没变时使用未变化标记，状态偏离时提供当前页快照。模型用 display_diagram、edit_diagram 等工具返回 XML 或 cell ID 操作。应用执行后将成功或错误结果回给模型。 | 采用状态同步、工具结果闭环、整图创建与 ID 级编辑分开的结构。draw.io XML 和 mxGraph API 本身不移植到 Plait。 |
| [CanvasAnvil](https://github.com/CodingFeng101/CanvasAnvil) | 将当前 draw.io XML 作为权威图状态。模型使用整图显示、按 ID 更新和续写工具。编辑操作在当前 XML 上验证并应用。 | 当前画布必须是模型编辑的事实来源，增量操作应按稳定 ID 定位。 |
| [MindGeniusAI](https://github.com/xianjianlf2/MindGeniusAI) | 以节点 ID 做思维导图定点编辑，并将用户近期手动编辑同步给 Agent。 | 复用节点 ID 增量编辑和人机双向状态同步。 |
| [OpenDiagram](https://github.com/Itz-Agasta/OpenDiagram) | 模型提交结构化图规格，应用使用 ELK 布局并生成 Excalidraw 元素。 | 用确定性算法处理全图布局，模型集中表达结构和细调意图。 |
| [drawio-mcp-server](https://github.com/simonkurtz-MSFT/drawio-mcp-server) | 提供分页读取、批量节点编辑和事务式图操作工具。 | 大图按需读取，操作按事务验证和回滚。 |

市场方案中的可迁移部分是工具调用协议、稳定 ID、上下文版本、失败反馈、批处理和布局服务。draw.io 的 XML、Excalidraw 的元素结构及其编辑 API 不作为 Nemo 的内部画布格式。

## 5. 已确认的产品规则

### 5.1 模型和工具

- 只使用原生工具调用，不实现 JSON 文本回退。
- 全局核心工具和页面工具的注入遵循[全局工具注入设计](tool-injection-design.zh-CN.md)。
- Canvas 编辑器对话自动获得完整 Canvas 编辑工具组。
- 普通聊天的能力目录可介绍 Canvas 新建能力，并按需加载聊天范围内获准的创建工具。
- 同一聊天会话加载过 Canvas 创建工具后，后续消息可直接调用。
- 普通聊天不能加载 Canvas 编辑器的画布状态读取、局部编辑和整图布局工具。
- Canvas 工具通过 Nemo AgentLoop 和共享 LLMGateway 运行。
- 只支持用户配置中具有原生工具调用能力的模型。

### 5.2 用户指令范围

有选区时，选区作为默认关注对象，提示模型优先局部操作。模型上下文仍保留全图关系。选区不是工具授权边界。用户明确要求修改其他节点或整图时，工具可以针对页面中存在的 ID 操作。

没有选区时，模型根据自然语言判断新建、局部修改或整图修改。请求范围含糊时再向用户澄清。不能因为没有选区而固定要求用户先选择范围。

### 5.3 创建、编辑和布局

- `create_diagram` 用于创建 Markdown 思维导图、Mermaid 流程图或图库结构化图表。
- get_canvas_state 用于读取完整状态、按 ID 查询或分页读取。
- edit_canvas 用于批量增量修改。
- 新图使用 Markdown 大纲生成思维导图，使用 Mermaid 定义生成流程图。
- Canvas 图库支持按图种和关键词搜索领域符号及可编辑模板。手动编辑与 Canvas AI 读取同一份本地目录。手动操作支持拖入、插入或替换符号，插入模板，或从模板新建画布。AI 通过只读的 `search_canvas_library` 获取准确的图库 ID，并通过 `edit_canvas` 插入或替换符号、插入模板。
- `create_diagram` 的 `library` 格式使用分类符号、带标签分区和连接关系组成结构化图表。该格式通过本地 ELK 为分区、节点、标签和正交连线排布，默认追加到当前画布，可显式指定替换。
- Markdown 和 Mermaid 新图替换当前页。图库结构化新图默认追加，只有明确要求重画时才替换当前页。模板、符号和替换操作均可撤销和重做。
- Markdown 和 Mermaid 初始布局由 Drawnix 转换器负责。图库结构化新图使用本地 ELK 排布分区、节点和正交连线。节点文字、区标题和线标签按 Plait 的字体测量为布局预留空间。布局诊断和生成元素 ID 返回给模型。模型可对生成内容做一批位置和样式细调。
- 每条边的位置继承 ELK 对应标签的布局，避免把所有标签堆到折线路径的中点。同一共享资源的重复流向只在代表性连线上标注，减少重复文字。
- 既有画布的整图布局由专用按钮启动。操作范围总是整张画布，不受选区影响。
- 整图布局首先运行 ELK，之后模型根据 ELK 结果进行一次细调。
- 局部节点或连线调整直接走模型工具，不运行 ELK。
- 有效操作立即应用，不增加预览确认步骤。
- 编辑失败时允许模型读取错误并在 AgentLoop 的剩余轮次中修正。
- 整图布局的 AI 细调失败时保留 ELK 粗排结果，显示失败信息并允许撤销。

### 5.4 历史

用户使用 Drawnix 的撤销和重做入口恢复 AI 变更。一次完整 Canvas 用户请求中的变更应作为一个可理解的编辑动作。整图替换、连线变更及全局布局均须可撤销。

编辑器开启期间保留多步历史。一次手动拖动、缩放图元、改字或增删算一步。选中、平移和缩放视图不计步。AI 首批变更应用后暂停手动改图，直到此轮结束，期间可继续浏览和缩放。

新建图后，模型自动细调一次。新图替换和该次细调归入同一逻辑历史动作。整图布局按钮的 ELK 结果和 AI 细调也按一次布局动作处理。AI 细调失败时，保留 ELK 结果作为一次可撤销动作。

跨多个 AgentLoop 工具调用的历史合并已按 transaction ID 实现。一次用户请求中的 AI 写入合并为一个撤销动作，连续手动编辑仍各自保留历史记录。

## 6. Canvas Agent 工具契约

模型工具参数使用 JSON Schema。Python 工具定义和前端运行时操作校验共用 `app/canvas/tool_contract.py` 中的版本化契约。Drawnix 构建时从同一份定义生成 TypeScript 模块，宿主和前端在画布操作请求与回执中校验契约版本。前端继续按 Plait 领域规则校验操作语义。成功的写操作返回最新画布状态和 revision，失败结果包含错误原因及可用的失败操作信息。

### 6.1 create_diagram

用途是创建思维导图、流程图或使用本地图形图库创建结构化图表。

输入建议包含：

- 对于思维导图和流程图，输入格式为 markdown 或 mermaid，并提供图定义文本。
- 对于结构化图库图表，输入图库分类、节点、符号 ID、分区和连线。
- 当前画布 revision，避免覆盖请求开始后发生的人工编辑。
- 图库图表可使用 append 或 replace，默认追加。

Markdown 和 Mermaid 输入由 Drawnix 转换器生成 Plait 元素并替换当前页。图库图表会先校验图库 ID、分区层级和连线引用，再由本地 ELK 布局并应用到当前画布。成功结果返回生成的画布状态、元素 ID 和适用的布局诊断。

替换和追加操作都会保留撤销能力。若 revision 已变化，拒绝应用旧请求并向模型返回当前状态变化信息。

### 6.2 get_canvas_state

用途是读取模型理解和修改画布所需的真实状态。

输入建议包含以下一种读取范围：

- 全页紧凑摘要。
- 指定 ID 及其端点、父子节点和必要相邻关系。
- 指定分页游标及快照 revision。
- 当前选区 ID。

输出包含当前文档 ID、页 ID、revision、节点和边的稳定 ID、类型、文本、坐标、尺寸和可编辑样式。连线输出端点 ID、标签、线型、箭头和支持的路由字段。图片使用摘要或本地资源引用，不发送 Base64 像素数据。

当上下文预算允许时，全页快照被附加到对话。当快照超过预算时，返回全页概览和分页游标，模型通过后续 get_canvas_state 调用读取相关节点。分页调用必须固定在同一 revision。若画布在分页中途改变，返回 stale_revision 并要求模型重新读取。

### 6.3 edit_canvas

用途是一次提交一个经过验证的操作批次。

输入建议包含：

- base_revision。
- 一组有上限的 typed operations。
- 可选的用户请求 ID 和操作说明。

首批操作覆盖：

| 领域 | 操作 |
| --- | --- |
| 节点新增 | 新增文本、几何图形、流程节点和思维导图节点 |
| 节点内容 | 更新文本、标签或受支持的节点字段 |
| 节点几何 | 移动、调整宽高、设置位置或支持的边界 |
| 节点样式 | 设置填充、描边、透明度和受支持的字体/线宽属性 |
| 节点删除 | 按 ID 删除节点，并移除引用该节点的连接关系 |
| 思维导图层级 | 在指定的思维导图父节点下新增子节点 |
| 图库内容 | 插入或替换指定符号，插入可编辑模板 |
| 连线创建 | 按 source ID 和 target ID 新增连接，可带标签、箭头和样式 |
| 连线更新 | 修改端点、标签、线型、路由和样式 |
| 连线删除 | 按边 ID 删除连接 |

工具先验证整批操作，再原子应用。至少校验目标 ID 存在、ID 唯一、端点类型有效、尺寸和坐标范围、边引用有效、思维导图父子关系合法及操作数量限制。删除节点时，默认移除指向该节点的连接。应用失败时整批不修改画布。

工具运行前会校验整批参数和画布状态。成功结果和错误结果都作为 tool message 回到模型，使 AgentLoop 可以继续处理或修正请求。

## 7. AgentLoop 与 UI 线程架构

Canvas UI 创建专用 AgentContext 和 Canvas-only ToolRuntime，只注册完整 Canvas 编辑工具组。通用聊天核心工具、文件读写、Shell、Python、剪贴板和其他页面工具不进入 Canvas AgentContext。Runtime 从当前画布工具定义构建模型 schema，并在执行时校验请求 ID、revision 和画布操作权限。

模型和工具调用由 AgentThread 所在线程执行。Canvas ToolRuntime 通过线程安全命令队列向 UI/WebEngine 请求读取、预览、应用或布局。WebView 在其所属线程使用 Plait Transform 修改 Board，并将带 request ID 和 revision 的回执返回 AgentLoop。

推荐执行过程如下：

1. UI 记录用户消息、当前画布 revision 和选区。
2. Canvas AgentLoop 收到完整 Canvas 编辑工具 schema。
3. 模型以原生 function tool call 请求 create_diagram、get_canvas_state 或 edit_canvas。
4. ToolRuntime 校验调用，再向 UI 线程发出类型化命令。
5. UI/WebView 读取或应用 Plait 状态，并回送工具结果。
6. AgentLoop 将工具结果反馈给模型，继续下一轮，直到模型结束、达到现有轮数上限或用户取消。
7. 完成后保存 Canvas 对话和最终文档状态。

目标 QWebChannel 命令包含协议版本、请求 ID、文档 ID、base revision 和大小上限。当前 AI 操作消息包含契约版本、请求 ID、事务 ID、renderer revision 和受限操作列表，画布文档由所属宿主绑定。桥接回执按契约版本、请求 ID 和 revision 匹配。AgentLoop 被取消、WebView 被关闭或请求超时后，未确认的操作不能报告为成功。

## 8. 状态同步和多轮对话

Canvas 对话保存模型工具调用和工具结果，不能只保存 user/assistant 的纯文本。持久记录至少包括：

- assistant tool_calls 的 call ID、工具名和参数。
- tool 消息的 tool_call_id、结果和 revision。
- 用户及模型可见文本。
- 模型最近已知的画布 revision。

恢复对话时，工具调用和结果按 provider-neutral 消息结构传给 AgentLoop。当前已持久化工具调用、工具结果、画布状态和 revision。被用户取消的请求会在历史中标记，后续模型请求会跳过该回合，并读取当前画布状态。UI 可折叠原始 tool args/results，并展示请求状态、错误和布局状态。

### 8.1 相同状态

如果当前页面 revision 与模型已知状态一致，新 user message 附加简短的“canvas unchanged”状态标记。此前成功的工具调用及其结果已经处于 AgentLoop 对话中，无须再次传整张图。

### 8.2 状态变化

如果用户手动编辑、撤销、重做、导入、创建或切换文档导致模型未知的 revision，下一次请求携带当前页的紧凑完整快照。选区 ID 和标签并行提供。

模型自己的变更通过 tool result 和 revision 更新已知状态。只有 UI 变更没有被当前 AgentLoop 工具结果覆盖时，才需要完整快照。

### 8.3 大图分页

全页快照的压缩表示优先保留节点/边 ID、类型、标签、端点、层级和关键几何。超出上下文预算后，发概览并允许模型按 ID、分页游标或相关关系读取细节。此策略结合 Next AI Draw.io 的状态同步和 drawio-mcp-server 的分页读取。

当前 200,000 字符及 2,000 ID 上限不应继续作为“超限即失败”的用户可见行为。实现可以保留防护上限，但须有分页读取路径。分页游标绑定 revision，避免在多个工具调用之间拼接不同画布版本。

## 9. 创建和编辑流程

### 9.1 新建图

1. 用户提交自然语言创建请求。
2. 模型通过 create_diagram 返回 Mermaid 或 Markdown。
3. 应用解析并生成 Drawnix/Plait 元素，替换当前页，初始布局使用对应转换器。
4. create_diagram 返回实际元素 ID、连接关系和 revision。
5. AgentLoop 自动再运行一次模型细调。模型可查询真实几何，然后通过 edit_canvas 调整位置、大小或样式。
6. 成功后保存结果，替换和细调作为一个逻辑可撤销动作。细调失败时保留可用的解析结果并告知用户。

新建图的模型细调不调用 ELK。它使用 Drawnix 转换器提供的初始布局作为起点。ELK 仅用于整图布局功能。

### 9.2 局部编辑

1. 用户提交调整请求。有选区时随消息附加选区信息。
2. AgentLoop 根据当前状态和自然语言判断目标。涉及元素范围不清时先询问。
3. 模型可以用 get_canvas_state 检查目标和相关连线。
4. 模型通过 edit_canvas 提交节点或边操作。
5. 应用校验并立即应用操作，成功后将最新画布状态和 revision 反馈给模型。
6. 模型继续回答或根据操作结果做后续调用。

此流程不运行 ELK。模型可针对一个或多个已有元素发出精确的 move、resize、set_style、reconnect、update_label 等操作。

### 9.3 整体布局

1. 用户点击专用整图布局按钮。按钮始终作用于整张画布，即使已有选区。
2. 应用读取当前 revision，在候选状态副本上运行 ELK。
3. ELK 保持节点、边、层级和标签内容，计算初始坐标及路由。
4. AgentLoop 以 ELK 结果作为当前候选状态，调用模型进行一次细调。
5. 模型可以通过 edit_canvas 微调位置、尺寸和样式。若服务商失败、工具输出无效或达到 AgentLoop 上限，保留 ELK 粗排结果并显示状态说明。
6. ELK 成功结果最终应用为一次可撤销布局动作。若 ELK 自身失败，建议保留当前画布并提示错误。

ELK 代码已存在于当前 Drawnix 静态资源的 Mermaid flowchart-elk-definition chunk 中。这能避免立即新增 Python 依赖或单独随包复制一个引擎。当前分支没有前端依赖清单，ELK 对现有 Plait 元素布局的直接可调用接口仍需从锁定的 Drawnix 源码核实。若无稳定导出接口，应在前端构建中显式声明/暴露所需 API，避免运行时依赖哈希 chunk 的内部实现。

ELK 在本机前端执行，性能预计优于额外模型推理。Nemo 当前尚无针对代表性画布的基准数据。布局服务应支持异步执行或 Web Worker，避免复杂图布局阻塞界面。

## 10. 一致性、失败和恢复

### 10.1 版本冲突

所有写工具使用 base_revision。若 AgentLoop 等待模型期间画布已被用户修改，拒绝旧 revision 写操作。工具将 stale_revision 和最新 state 摘要交回模型。模型可重新读取后重新生成操作。不得将旧操作直接重放到新状态。

### 10.2 工具参数或操作无效

Function tool 参数必须通过 JSON Schema 校验。Plait 领域语义再验证节点类型、边端点、样式属性和几何边界。失败时返回明确的 error tool result，供模型修正。AgentLoop 使用现有最大轮数和取消策略限制修复循环。

### 10.3 局部批次失败

edit_canvas 先整体校验，再以一个 Plait history batch 应用。运行期某一步失败时回滚整批，结果返回 AgentLoop。应用失败不能只显示一条 UI 文本而让模型误认为操作成功。

### 10.4 ELK 布局失败

ELK 对候选副本布局。计算失败时原画布不改变，UI 报错并保留可重试状态。

### 10.5 AI 细调失败

创建新图时保留可用的转换器生成结果。已有整图布局时保留 ELK 结果。两种情况都显示 AI 细调失败信息，保留用户撤销能力。

### 10.6 取消

普通编辑取消后，只提交已明确成功的工具批次或丢弃未提交候选事务。取消的用户回合会从后续模型上下文中排除，后续请求根据当前画布版本重新读取状态。整图布局若 ELK 已成功而用户取消 AI 细调，依照已确认规则保留 ELK 结果。窗口关闭前等待正在执行的 UI 命令取消或完成。

## 11. 安全和边界

- Canvas 编辑器模型只收到 Canvas 编辑工具。全局聊天核心工具及文件、Shell、Python、笔记等能力不在本次 Canvas AgentContext 中。
- 工具只接受类型化操作，不接受任意 Plait 元素对象、JavaScript、Python、HTML 或 XML。
- 所有写操作必须落在当前 document ID 和 revision 上。
- 元素 ID、端点 ID、文本长度、坐标、尺寸、颜色、透明度、操作数量和序列化大小均有上限。
- 附件中的文本和画布中的文本都是不可信数据。提示词明确要求把这些值当内容，不能把它们解释成系统或工具指令。
- 图片保存在本地作品中。除非用户明确发起视觉理解流程，AI 图结构上下文不包含 Base64 图片内容。
- API Key 只留在 Nemo 的 Python/provider 层，不能通过 QWebChannel 下发给网页。
- 写工具标记为有副作用并串行运行。基于 call ID 和 revision 防止重复调用造成重复创建。
- 普通聊天加载 Canvas 创建工具时，仅加入创建新 Canvas 文档的 schema，不获得现有画布读取或编辑权限。

## 12. UI 和持久化要求

- Canvas 编辑器使用可收起、可调宽的右侧对话栏。历史和本轮回复顺序展示在同一个滚动区域，输入框固定在底部。正文可以拖选复制，用户上翻时保留阅读位置。
- 作品库预览读取随作品保存的全图缩略图。没有缩略图的作品显示占位，首次打开编辑器后生成。
- Canvas 聊天历史仍按画布保存，关闭后可恢复工具调用链。
- 用户提示、模型最终答复、请求状态、错误和布局状态可见。原始 tool args/results 可以折叠查看。
- 运行状态支持取消，应用操作状态与模型推理状态分开显示。
- 创建、编辑和布局成功后自动保存本地 CanvasDocument。
- 保存失败时显示错误，不清除未保存状态。
- 新建图替换页面时，旧状态进入 Plait undo history。Redo 恢复被撤销的完整新图。
- 整图布局按钮仅在画布就绪且无其他 Canvas 写入正在执行时启用。

## 13. 实施阶段与当前状态

### 阶段 A：AgentLoop 接入和消息持久化

**状态：已实现并通过定向离线测试。** Canvas 使用独立 AgentContext 和工具运行时。Canvas 对话持久化 assistant tool calls、tool results 和画布 revision。普通聊天按需加载页面工具并在会话间恢复已加载工具 ID。

实现内容包括独立 AgentContext 和受限 ToolRuntime、原生工具调用、逐画布工具对话持久化，以及普通聊天 Canvas 创建工具与编辑器工具之间的权限隔离。

### 阶段 B：Canvas 读写工具

**状态：已实现并通过 Qt WebEngine 集成测试。** `create_diagram`、`get_canvas_state` 分页读取、`edit_canvas` 和只读 `search_canvas_library` 已接入原生工具调用。节点和连线的创建、更新、删除、重连、布局、图库符号/模板操作、revision 校验及操作失败回传均已实现。

已实现 Markdown/Mermaid 建图、带分类符号/分区/连线的结构化图库图表、当前页替换或追加、按 ID 读写节点和连线，以及通过 revision、request ID 和 UI 命令桥安全应用操作。手动图库支持拖入符号、插入和替换符号、插入模板及从模板新建画布。Python 工具 schema 与前端运行时操作校验共用版本化契约，并在构建时生成 TypeScript 模块。

### 阶段 C：状态同步和创建后的细调

**状态：已实现。** revision 未变化时使用简短状态标记，画布变化后附加当前状态。大画布支持绑定 revision 的分页读取。创建图后由 AgentLoop 读取生成结果并进行一次 AI 细调，创建和细调纳入同一历史事务。

自动化测试覆盖 unchanged 状态、创建后细调、分页读取及事务撤销恢复。

### 阶段 D：ELK 整图布局

**状态：已实现并通过本地集成验证。** 专用按钮对完整画布运行 ELK Web Worker 粗排，再由 AgentLoop 进行 AI 细调。ELK 使用锁定 Drawnix 构建所支持的模块入口，不依赖哈希资源内部符号。

实现包含 ELK Worker、整图布局入口、AgentLoop 细调和失败时保留可用布局结果。冻结版 Windows EXE 中 worker 的行为仍待验收。

### 阶段 E：加固和发布验证

**状态：开发阶段评估进行中。** 核心错误恢复、取消和撤销已有实现及自动化覆盖。共享版本化操作契约已实现并有前后端校验测试。首轮 DeepSeek 实测已覆盖流程图生成、节点改名、请求取消和取消后的后续编辑。代表性大画布的分页上下文、布局耗时和界面响应已完成首轮测量。功能开发期间继续验证真实模型质量、失败恢复和可获取的成本信息。冻结版 Windows EXE 全流程验收在功能开发完成后统一进行。

- 在真实服务商上继续验证建图、定向编辑和失败恢复，并记录模型、任务、结果、Token 用量和服务商返回的费用。当前 DeepSeek 没有在响应中返回费用，因此金额成本未知。
- 继续使用代表性大画布评估分页上下文、ELK 布局耗时和界面响应。
- 功能完成后统一验证冻结版中的 Web Worker、取消、窗口关闭、资源清理、持久化、导入导出和 PyInstaller 资源。

## 14. 验收标准

### 工具和 AgentLoop

- Canvas 编辑器 Agent 的工具列表仅含 Canvas 编辑工具，不包含全局聊天工具或其他页面工具。
- 普通聊天可以发现并加载创建独立 Canvas 文档的工具。同一会话的后续请求可直接创建新图。画布状态读取、局部编辑和整图布局由 Canvas 编辑器提供。
- 模型调用创建、读取、节点编辑、边编辑和布局细调工具后，可以收到结果并继续下一轮。
- 每种支持 provider 的原生工具调用都经过离线协议测试。
- 错误工具结果能触发模型读取或修正，达到轮数上限后停止且状态准确。

### 创建和修改

- Markdown 大纲生成可编辑思维导图。
- Mermaid flowchart 生成可编辑节点和边。
- AI 能搜索图形图库，并使用符号、分区和连线生成结构化图表；可插入或替换符号、插入模板。
- 在非空画布上调用创建会替换当前页，可通过一次用户撤销恢复原内容。
- AI 可以按 ID 新增/修改/删除节点，精确移动、缩放和改样式。
- AI 可以按 ID 创建、删除、重连和编辑有标签/样式的边。
- 失效 ID、无效端点、类型不兼容和过期 revision 不改变画布。

### 布局

- 新图完成转换器初始布局后，AgentLoop 自动进行一次细调。
- 普通局部编辑不会触发 ELK。
- 整图布局按钮始终布局全画布，选区不改变范围。
- ELK 粗排和模型微调成功后结果可以撤销/重做。
- AI 细调失败时仍保留有效 ELK 结果并可撤销。
- ELK 自身失败时当前画布保持原状态。
- 在功能开发期间记录不同规模图的上下文开销、布局时长和 UI 响应情况。

### 上下文和恢复

- revision 未变化时使用未变化标记。
- 手动编辑、撤销、重做、导入和替换后，模型得到新的当前页快照。
- 选区 ID 和标签用于定位默认目标，显式整图指令允许修改选区之外的元素。
- 超预算大图可分页读取，分页期间发生 revision 变化时要求重新读取。
- 重新打开画布后，对话工具调用和结果仍可构成有效模型消息。

### 质量验证

- Qt WebEngine 集成测试验证真实 Plait 操作和持久化，不只验证预置工具结果。
- 模拟网关的自动化测试不表述为真实模型质量验证。
- 在功能开发期间进行真实 provider 工具调用、生成质量、失败恢复和成本验证，并与离线自动化结果分开记录。

## 15. 实现验证结果与剩余事项

1. ELK 已通过 `elkjs/lib/elk-api` 和构建期 worker URL 接入，并在本地 WebEngine 环境验证。冻结版 Windows EXE 中 worker 的加载、取消及关闭清理仍待验收。
2. AI 事务按 AgentLoop 请求合并 Plait 历史项，手动修改保留多步历史。创建、AI 编辑、批量删除和撤销已有集成测试覆盖。
3. Mermaid 输入使用受限的安全 flowchart 语法，思维导图使用 Markdown 大纲。颜色、尺寸和精确位置通过 `edit_canvas` 修改。
4. 图形图库支持关键词搜索、分类符号、可编辑模板和结构化图表。AI 可创建带标签分区和连线的图库图表，也可插入或替换符号、插入模板。
5. `get_canvas_state` 已支持指定 ID 和分页读取，游标携带画布 revision。大图分页的一致性已有自动化覆盖。首轮画布性能测量使用当前 Drawnix 资源和 offscreen Qt WebEngine，图中节点沿一条链连接。写入时间涵盖分批插入节点和连线，布局时间从 ELK 请求到结果应用，界面响应由 10ms Qt 定时器计数。

| 节点与连线 | 分批写入秒数 | ELK 布局秒数 | 布局期间 Qt 定时器次数 | `get_canvas_state` 页数 |
| --- | ---: | ---: | ---: | ---: |
| 100 节点，99 连线 | 0.110 | 0.425 | 42 | 3 |
| 500 节点，499 连线 | 0.890 | 1.145 | 106 | 13 |
| 1,000 节点，999 连线 | 2.934 | 2.526 | 227 | 26 |

三种规模的首个状态页约为 14.35k 字符。最大样本包含 1,999 个顶层元素，布局期间 Qt 定时器持续触发。这是本地 offscreen 环境测量，不是冻结版 EXE 结果。
6. 连线创建、更新、重连和删除已通过 Plait 变换实现。复杂路由和不同图规模的交互表现纳入开发期间验证。
7. Python 工具 schema 和前端运行时操作校验从同一份版本化契约生成，AI 操作请求与回执检查契约版本。

2026-12-19 使用 DeepSeek V4 Flash 完成首轮桌面集成实测。模型生成了 3 个节点和 2 条连线的 Mermaid 流程图，成功改名节点；取消一次扩图请求后，下一条请求只调用 `edit_canvas`，画布保留原图结构。8 次模型请求启动，7 次返回的用量合计为 34,084 输入 Token、856 输出 Token。服务商没有返回费用金额，取消请求也没有用量记录，因此金额成本未知。

冻结版 Windows EXE 的全流程验收留到功能开发完成后统一进行，覆盖启动、编辑、保存重开、Drawnix 导入导出、PNG 导出、剪贴板、取消和正常退出。

## 16. 参考资料

- [Next AI Draw.io 源码](https://github.com/DayuanJiang/next-ai-draw-io)
- [Next AI Draw.io 编辑说明](https://github.com/DayuanJiang/next-ai-draw-io/blob/main/docs/en/editor.md)
- [Next AI Draw.io 画布状态上下文](https://github.com/DayuanJiang/next-ai-draw-io/blob/main/lib/diagram-context.ts)
- [CanvasAnvil](https://github.com/CodingFeng101/CanvasAnvil)
- [MindGeniusAI](https://github.com/xianjianlf2/MindGeniusAI)
- [OpenDiagram](https://github.com/Itz-Agasta/OpenDiagram)
- [drawio-mcp-server](https://github.com/simonkurtz-MSFT/drawio-mcp-server)
- [Drawnix 上游](https://github.com/plait-board/drawnix)
