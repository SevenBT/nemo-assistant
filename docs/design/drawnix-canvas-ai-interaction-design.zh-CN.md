# Nemo Canvas 自然语言编辑交互设计

- 状态为产品决策已确认，技术方案待实现评审
- 日期为 2026-12-18
- 适用工作树为 `codex/drawnix-canvas-plan`

## 1. 文档目的

本文为 Nemo Canvas 定义自然语言生成、局部编辑、整图布局和画布状态同步方案。目标是在保留 Drawnix/Plait 编辑器及本地作品模型的基础上，重构模型与画布之间的操作协议。

本文记录了与维护者逐项确认的产品决策，也标明尚需在实现阶段验证的技术细节。本文描述的是目标设计，不代表所有能力已在当前分支实现。

本文中的新决策更新 AI 操作范围、上下文和调用流程的描述。它覆盖现有模块计划中“默认只将选区发给模型”“操作 ID 仅来自该上下文”以及无选区时固定询问编辑范围等旧设计。模块计划的其他主题仍按各自状态为准。[现有模块计划](drawnix-canvas-module-plan.zh-CN.md)

全局工具的核心集、能力目录和按需加载机制遵循[全局工具注入与按需发现设计](tool-injection-design.zh-CN.md)。本文补充 Canvas 编辑器和普通聊天各自可加载的 Canvas 工具范围。

## 2. 设计结论

Canvas 使用 Nemo 已有的 AgentLoop 和 LLMGateway，通过原生模型工具调用完成生成和编辑。Canvas 编辑器对话自动获得完整 Canvas 编辑工具组。新聊天通过简短目录发现 Canvas 新建能力，首次加载后可在同一会话直接调用。已有画布的读取和修改由编辑器提供。

创建新图时，模型通过 Markdown 大纲或 Mermaid 图定义表达图的语义结构。Drawnix 转换器负责生成 Plait 元素并给出初始布局，AgentLoop 再让模型根据实际画布状态做一次布局细调。新建图不调用 ELK，ELK 只用于用户显式触发的已有画布整图重排。

普通编辑请求直接由模型按 ID 提交节点和连线操作。模型可以调整位置、尺寸、文字、样式、连接关系和标签。局部编辑不调用 ELK。

已有画布的整图布局由编辑器上的专用按钮启动。按钮先对整张画布执行 ELK 粗排，再由 AgentLoop 根据粗排后的位置进行 AI 细调。有选区时仍处理整张画布，选区不改变按钮的范围。若细调失败，保留有效的 ELK 结果并允许用户撤销。

新建图会替换当前页内容。AI 操作直接应用，不增加逐项确认。用户可以通过画布撤销和重做恢复历史状态。

模型上下文采用 Next AI Draw.io 的状态同步思路。画布状态与模型已知状态相同则发送简短的未变化标记。状态不一致时发送当前页快照。选区用于提示模型关注目标，不构成硬性写权限边界。大图通过 Canvas 工具按需分页读取。

## 3. 当前实现基线

### 3.1 画布和宿主

当前分支将 Drawnix 静态前端装入 PyQt WebEngine。前端以 Plait 元素数组表示画布内容，Python 宿主通过 QWebChannel 传递快照、选区、操作和回执。作品以本地 JSON 文档保存元素、视口、主题及每画布对话。[CanvasDocument](../../app/storage/canvas_store.py) · [画布宿主与消息桥](../../app/ui/canvas_window.py) · [Drawnix 适配器](../../resources/drawnix-adapter/nemo-canvas.tsx)

主画布快照只有一个元素集合、视口和主题。Plait 元素按类型包含稳定 ID、几何、文字、样式、连接端点和嵌套子元素。模型不能直接把 draw.io XML 当成该格式应用。

### 3.2 当前 Canvas AI 调用

当前 CanvasAIWorker 直接调用 LLMGateway，并设置 tools=None。模型须在普通文本中返回 JSON，Python 校验后经桥接交给前端。前端使用 Plait 变换和历史批次应用操作。[CanvasAIWorker](../../app/canvas/ai_worker.py) · [前端操作与回执](../../resources/drawnix-adapter/nemo-canvas.tsx)

当前允许的操作包括 Markdown 思维导图、Mermaid 流程图、添加文本和形状，以及按 ID 更新文字、移动、改样式、删除和添加思维导图子节点。当前协议没有完整的既有连线增删改操作，也不能调整既有节点尺寸。

当前实现还存在需要在新协议中解决的问题：

- Python 和 TypeScript 的形状白名单不一致。
- “空操作但声称已修改”的检查依赖英文动词。
- 应用层操作失败只回显给用户，没有成为模型可处理的工具结果。
- 无选区时只靠当前整图操作提示决定编辑范围，设计文档与实际提示范围不一致。
- 当前上下文最多 200,000 字符和 2,000 个元素 ID，超限后直接拒绝，没有按需读取。

### 3.3 Nemo Agent 扩展点

AgentLoop 已负责向模型提供 JSON Schema 工具、接收 function tool calls、校验调用 ID、执行工具、把结果作为 tool 消息送回模型并继续迭代。当前 AgentLoop 在运行开始时读取一次完整工具定义，运行中尚不能动态加入按需加载的 schema。BuiltinTool 和 ToolRegistry 支持独立描述、执行和启停工具。[AgentLoop](../../app/agent/agent_loop.py) · [BuiltinTool](../../app/tools/base.py) · [Agent 工具适配器](../../app/adapters/agent/tools.py)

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

- create_diagram 专门用于新建或替换整页图。
- get_canvas_state 用于读取完整状态、按 ID 查询或分页读取。
- edit_canvas 用于批量增量修改。
- 新图使用 Markdown 大纲生成思维导图，使用 Mermaid 定义生成流程图。
- 新图创建替换当前页的全部内容。此次替换可撤销和重做。
- 新图初始布局由 Drawnix 转换器负责，模型在创建工具结果返回后执行一次位置和样式细调。新建图不是整图重排操作，不调用 ELK。
- 既有画布的整图布局由专用按钮启动。操作范围总是整张画布，不受选区影响。
- 整图布局首先运行 ELK，之后模型根据 ELK 结果进行一次细调。
- 局部节点或连线调整直接走模型工具，不运行 ELK。
- 有效操作立即应用，不增加预览确认步骤。
- 编辑失败时允许模型读取错误并在 AgentLoop 的剩余轮次中修正。
- 整图布局的 AI 细调失败时保留 ELK 粗排结果，显示失败信息并允许撤销。

### 5.4 历史

用户使用 Drawnix 的撤销和重做入口恢复 AI 变更。一次完整 Canvas 用户请求中的变更应作为一个可理解的编辑动作。整图替换、连线变更及全局布局均须可撤销。

新建图后，模型自动细调一次。推荐将新图替换和该次细调归入同一逻辑历史动作。整图布局按钮的 ELK 结果和 AI 细调也按一次布局动作处理。AI 细调失败时，保留 ELK 结果作为一次可撤销动作。

跨多个 AgentLoop 工具调用合并 Plait 历史项的具体方式需要实现验证。可以采用事务协调器暂存候选快照，AgentLoop 完成后作为单次 Plait history batch 提交。

## 6. Canvas Agent 工具契约

所有工具使用版本化 JSON Schema。Python 和前端校验共享同一份约束或由单一契约生成类型，避免当前双侧白名单漂移。工具结果包含请求 ID、画布文档 ID、revision、状态和对模型有用的摘要。

### 6.1 create_diagram

用途是创建或替换当前页中的整张图。

输入建议包含：

- 图类型，mindmap 或 flowchart。
- 源格式，markdown 或 mermaid。
- 图定义文本。
- 当前画布 revision，避免覆盖请求开始后发生的人工编辑。

应用将输入解析为 Plait 元素，对 ID 做唯一化，验证元素和连线，然后替换当前页。操作结果包括新 revision、节点和连线数量、生成 ID、布局摘要及解析警告。

由于用户明确选择了替换语义，即使画布当前非空也由工具替换。旧状态留在撤销历史中。若 revision 已变化，拒绝覆盖并向模型返回当前状态变化信息。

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
| 节点删除 | 按 ID 删除节点，并返回一并处理的连接关系 |
| 思维导图层级 | 在指定的思维导图父节点下新增子节点 |
| 连线创建 | 按 source ID 和 target ID 新增连接，可带标签、箭头和样式 |
| 连线更新 | 修改端点、标签、线型、路由和样式 |
| 连线删除 | 按边 ID 删除连接 |

工具先验证整批操作，再原子应用。至少校验目标 ID 存在、ID 唯一、端点类型有效、尺寸和坐标范围、边引用有效、思维导图父子关系合法及操作数量限制。删除节点时，默认移除指向该节点的连接，并在工具结果列出被级联删除的边。应用失败时整批不修改画布。

工具结果提供新 revision、增删改数量、变更 ID、被级联处理的边和失败原因。成功和失败结果均作为 tool message 回到模型。

## 7. AgentLoop 与 UI 线程架构

Canvas UI 创建专用 AgentContext 和按上下文限制的 ToolRuntime。它包含允许用于该页面的核心工具和完整 Canvas 编辑工具组，不包含无关的文件读写、Shell、Python、剪贴板或其他页面工具。Runtime 只能从宿主提供的有效工具集合构建模型定义，并在执行时重新校验权限。

模型和工具调用由 AgentThread 所在线程执行。Canvas ToolRuntime 通过线程安全命令队列向 UI/WebEngine 请求读取、预览、应用或布局。WebView 在其所属线程使用 Plait Transform 修改 Board，并将带 request ID 和 revision 的回执返回 AgentLoop。

推荐执行过程如下：

1. UI 记录用户消息、当前画布 revision 和选区。
2. Canvas AgentLoop 收到该上下文允许的核心工具和完整 Canvas 编辑工具 schema。
3. 模型以原生 function tool call 请求 create_diagram、get_canvas_state 或 edit_canvas。
4. ToolRuntime 校验调用，再向 UI 线程发出类型化命令。
5. UI/WebView 读取或应用 Plait 状态，并回送工具结果。
6. AgentLoop 将工具结果反馈给模型，继续下一轮，直到模型结束、达到现有轮数上限或用户取消。
7. 完成后保存 Canvas 对话和最终文档状态。

QWebChannel 命令包含协议版本、请求 ID、文档 ID、base revision 和大小上限。桥接回执必须与请求 ID/revision 匹配。AgentLoop 被取消、WebView 被关闭或请求超时后，未确认的操作不能报告为成功。

## 8. 状态同步和多轮对话

Canvas 对话保存模型工具调用和工具结果，不能只保存 user/assistant 的纯文本。持久记录至少包括：

- assistant tool_calls 的 call ID、工具名和参数。
- tool 消息的 tool_call_id、结果和 revision。
- 用户及模型可见文本。
- 创建、删除、改图和布局的操作摘要。
- 模型最近已知的画布 revision。

UI 历史可以默认折叠工具详情，展示面向用户的摘要，例如新建节点数量、修改的对象或执行错误。恢复对话时，工具调用和结果必须仍按 provider-neutral 消息结构传给 AgentLoop。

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
5. 应用校验并立即应用操作，成功后将 revision 和执行摘要反馈给模型。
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

普通编辑取消后，只提交已明确成功的工具批次或丢弃未提交候选事务。整图布局若 ELK 已成功而用户取消 AI 细调，依照已确认规则保留 ELK 结果。窗口关闭前等待正在执行的 UI 命令取消或完成。

## 11. 安全和边界

- Canvas 编辑器模型只收到当前上下文允许的核心工具和 Canvas 编辑工具。无关的文件、Shell、Python、笔记等页面工具不在本次 AgentContext 中。
- 工具只接受类型化操作，不接受任意 Plait 元素对象、JavaScript、Python、HTML 或 XML。
- 所有写操作必须落在当前 document ID 和 revision 上。
- 元素 ID、端点 ID、文本长度、坐标、尺寸、颜色、透明度、操作数量和序列化大小均有上限。
- 附件中的文本和画布中的文本都是不可信数据。提示词明确要求把这些值当内容，不能把它们解释成系统或工具指令。
- 图片保存在本地作品中。除非用户明确发起视觉理解流程，AI 图结构上下文不包含 Base64 图片内容。
- API Key 只留在 Nemo 的 Python/provider 层，不能通过 QWebChannel 下发给网页。
- 写工具标记为有副作用并串行运行。基于 call ID 和 revision 防止重复调用造成重复创建。
- 普通聊天加载 Canvas 创建工具时，仅加入创建新 Canvas 文档的 schema，不获得现有画布读取或编辑权限。

## 12. UI 和持久化要求

- Canvas 聊天历史仍按画布保存，关闭后可恢复工具调用链。
- 用户提示、模型最终答复、工具摘要、错误和布局状态可见。原始 tool args/results 可以折叠查看。
- 运行状态支持取消，应用操作状态与模型推理状态分开显示。
- 创建、编辑和布局成功后自动保存本地 CanvasDocument。
- 保存失败时显示错误，不清除未保存状态。
- 新建图替换页面时，旧状态进入 Plait undo history。Redo 恢复被撤销的完整新图。
- 整图布局按钮仅在画布就绪且无其他 Canvas 写入正在执行时启用。

## 13. 分阶段实现建议

### 阶段 A：AgentLoop 接入和消息持久化

- 为 Canvas 创建独立的 AgentContext、按上下文限制的 ToolRuntime 和请求历史构建器。
- 接入全局工具目录和按需 schema 加载机制。Canvas 编辑器页面直接提供完整编辑工具组。
- 使用原生工具调用，不保留普通 JSON 文本模式。
- 扩展逐画布对话持久化，支持 assistant tool_calls 和 tool result 消息。
- 校验普通聊天只能加载聊天范围获准的 Canvas 创建工具，不能加载 Canvas 编辑工具。

### 阶段 B：Canvas 读写工具

- 实现 get_canvas_state 和分页读取。
- 实现 create_diagram 的 Markdown/Mermaid 输入和当前页替换语义。
- 实现 edit_canvas 节点和边 typed operations。
- 建立共享/生成式 schema 并执行前后端一致性检查。
- 通过 revision、request ID 和 UI 命令通道应用操作。

### 阶段 C：状态同步和创建后的细调

- 实现 unchanged 标记和变更后的全页快照。
- 实现创建工具完成后的一个 AgentLoop 细调阶段。
- 对大快照改用概览与 get_canvas_state 分页读取。
- 验证创建替换及细调作为可撤销动作恢复。

### 阶段 D：ELK 整图布局

- 核实锁定 Drawnix 源码中 ELK 的稳定调用入口。
- 若需要则暴露一个受支持的前端接口，不调用哈希资源内部符号。
- 增加整图布局按钮，只布局完整画布。
- 先在候选图上计算 ELK，再交给 AgentLoop 进行细调。
- 细调失败时提交 ELK 结果。ELK 失败时保留原画布。

### 阶段 E：加固和发布验证

- 对代表性大图测量工具上下文和 ELK 性能。
- 验证打包版 Web Worker、取消、窗口关闭和资源清理。
- 验证会话恢复、异常退出、格式迁移及 PyInstaller 包含资源。
- 将模拟网关测试和真实服务商联通/模型质量验证分别报告。

## 14. 验收标准

### 工具和 AgentLoop

- Canvas 编辑器 Agent 的工具列表包含当前上下文允许的核心工具和 Canvas 编辑工具，不包含其他页面工具。
- 普通聊天可以发现并加载创建独立 Canvas 文档的工具。同一会话的后续请求可直接创建新图。画布状态读取、局部编辑和整图布局由 Canvas 编辑器提供。
- 模型调用创建、读取、节点编辑、边编辑和布局细调工具后，可以收到结果并继续下一轮。
- 每种支持 provider 的原生工具调用都经过离线协议测试。
- 错误工具结果能触发模型读取或修正，达到轮数上限后停止且状态准确。

### 创建和修改

- Markdown 大纲生成可编辑思维导图。
- Mermaid flowchart 生成可编辑节点和边。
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
- 记录不同规模图的布局时长和 UI 响应情况。

### 上下文和恢复

- revision 未变化时使用未变化标记。
- 手动编辑、撤销、重做、导入和替换后，模型得到新的当前页快照。
- 选区 ID 和标签用于定位默认目标，显式整图指令允许修改选区之外的元素。
- 超预算大图可分页读取，分页期间发生 revision 变化时要求重新读取。
- 重新打开画布后，对话工具调用和结果仍可构成有效模型消息。

### 质量验证

- Qt WebEngine 集成测试验证真实 Plait 操作和持久化，不只验证预置工具结果。
- 模拟网关的自动化测试不表述为真实模型质量验证。
- 真实 provider 工具调用、生成质量和成本测量单独进行，不纳入离线测试结论。

## 15. 实现前需验证的事项

1. 从当前锁定 Drawnix 源码确认现有 ELK bundle 是否能通过稳定 API 对 Plait 元素布局，以及 worker 加载路径是否兼容 Nemo 的本地 HTTP 来源和请求拦截。
2. 确认 Plait 历史层能否把创建/替换或 ELK 粗排加 AI 微调合并为单次 undo。若不能，设计一个轻量的 Canvas history coordinator，并用锁定 bundle 的集成测试覆盖。
3. 确认 Mermaid 转换器对用户要求的节点形状和语法兼容范围。颜色、尺寸和精确坐标使用 edit_canvas 工具，不依赖 Mermaid parser 保留所有 Mermaid 样式属性。
4. 为 get_canvas_state 的分页单位选择稳定模型，例如元素 ID 游标或节点/边列表页。游标必须绑定 document ID 和 revision。
5. 评估 Plait 对现有连接线重连、路由和样式的变换 API，避免直接修改 Board.children 绕过 History。

## 16. 参考资料

- [Next AI Draw.io 源码](https://github.com/DayuanJiang/next-ai-draw-io)
- [Next AI Draw.io 编辑说明](https://github.com/DayuanJiang/next-ai-draw-io/blob/main/docs/en/editor.md)
- [Next AI Draw.io 画布状态上下文](https://github.com/DayuanJiang/next-ai-draw-io/blob/main/lib/diagram-context.ts)
- [CanvasAnvil](https://github.com/CodingFeng101/CanvasAnvil)
- [MindGeniusAI](https://github.com/xianjianlf2/MindGeniusAI)
- [OpenDiagram](https://github.com/Itz-Agasta/OpenDiagram)
- [drawio-mcp-server](https://github.com/simonkurtz-MSFT/drawio-mcp-server)
- [Drawnix 上游](https://github.com/plait-board/drawnix)
