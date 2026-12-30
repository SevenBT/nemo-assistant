# 开发笔记

> [English](../en/development-notes.md)

这些笔记记录了对贡献者有用的实现权衡取舍，刻意不包含本地助手规则或仅面向维护者的工作流偏好。

## 无边框窗口

- 窗口拖动使用 `startSystemMove()`，而不是用 Python 计算偏移量。
- 调整大小使用 QApplication 级别的事件过滤器加 `setGeometry()`，以避免 `startSystemResize()` 产生的幽灵边框。
- 空的边缘值应使用 `Qt.Edge(0)`。
- 不使用 `QSizeGrip`，因为它在这套无边框方案里无法可靠工作。
- Windows 11 下，主窗口还原时向 DWM 请求圆角，最大化时请求直角。该偏好需要随应用自行管理的最大化状态同步更新。
- 主标题栏是与窗口控制键共用的单行。左侧栏开关位于最左端，聊天、笔记和画布保持为居中的文字模块。便签和截图收进右侧固定的胶囊工具组，紧邻助手和设置工具组。设置入口使用 Fluent 标准齿轮图标，并紧邻窗口控制键左侧。工具组在各视图中预留固定宽度，因此助手开关显隐时胶囊位置保持不变。当前模块使用实心中性色选中态，各视图的搜索框保留在自身左侧列表内。

## 笔记助手气泡与 WebEngine

- Nemo 主窗口使用 PyQt6 和 qfluentwidgets 的 `FluentWindow`。笔记编辑器才使用 `QWebEngineView`。Windows 上由 Qt WebEngine 创建的 `Chrome_WidgetWin_0` 是 Chromium 的内部渲染承载面，不能当作 Nemo 主窗口使用。
- 笔记编辑器在后台预加载时不要创建 `Qt.Tool` 顶层预览窗口，也不要把 `QWebEngineView` 临时重新挂到另一个原生窗口。隐藏阶段使用 `WA_DontShowOnScreen`，只有宿主控件真正显示时才解除。
- AI 历史中的气泡必须是 `QScrollArea` 内的普通子控件。不要把 `QTextBrowser` 叠加到 `QTextEdit` 的 viewport 上，同时重写底层文档。Windows 焦点切换和 WebEngine 原生 surface 共存时，这种叠加容易造成主线程卡顿和窗口幽灵画面。
- 流式回复只能更新最后一条气泡。不要在每个 delta 到达时销毁并重建全部历史控件。切换笔记对话时也应复用已有控件，完整清空只允许在真正切换历史时执行一次。
- 笔记对话列表使用助手面板内的嵌入式 `QFrame` 和 `QListWidget`，宽度随助手面板缩放并限制在面板边界内。不要用 `QMenu` 等原生弹窗承载列表，它们会越过助手侧栏并跑到主窗口外面。
- 如果用户看到标题为 `Nemo Assistant` 的空白小窗，优先检查主线程是否在连续重建气泡、同步刷新历史或重新显示 WebEngine surface。这个小窗通常是 Windows 在主窗口短暂无响应时生成的幽灵画面，不代表应用主动创建了第二个会话窗口。
- 相关实现位于 `app/ui/assistant_chat.py`、`app/ui/note_ai_panel.py` 和 `app/ui/note_editor_host.py`。修改这些文件后至少运行 `tests/test_notes_workspace.py`，并覆盖气泡对象不会重复创建、WebEngine 预加载不创建顶层窗口这两类行为。

## 划词取词

- 划词取词优先使用 UI Automation，失败时回退到临时剪贴板复制。
- 剪贴板回退方案会注入 `Ctrl+C`，随后还原之前的剪贴板内容。
- 开发期间，全局 `Ctrl+C` 可能意外落到启动应用的终端上，因此取词层会处理 `KeyboardInterrupt` 并保持应用存活。

## 轻量模型传输

- 所有供应商共用 httpx 传输层；已移除 LiteLLM、OpenAI SDK 和后台 SDK 预热。启动不发送模型探测请求；首次调用仍可能受 DNS/TLS 和服务端延迟影响。
- 分别处理 Chat Completions、Responses、Claude Messages 和 Cohere Chat v2。provider 选择默认协议，模型条目可用 api_protocol 覆盖；未知厂商需要明确 api_base。Azure 使用资源地址下 /openai/v1，Model ID 填部署名称。
- LiteLLM 命名的配置字段和 keyring 槽位仅为兼容旧数据保留，不表示第二套调用体系。编辑模型保留额外字段，并可选择协议。
- 每个网关持有可关闭的连接池。池内使用单个后台 asyncio 循环，等待响应头、保活及读取中均可取消；单次取消不关闭其他请求。阶段超时和可选总时限分别处理。
- 收到协议结束事件并验证全部工具调用后才提交执行。无效 JSON、冲突 ID/签名、重复 ID、截断工具或缺少结束事件均报错。文本、推理或工具分片开始后不再整次重试，不自动换协议重发。
- Gemini 工具签名、Claude 签名内容块和 Responses 推理/输出项贯穿 Agent 多轮及 Message 持久化；保留图片和工具结果，不支持的内容报错。
- usage 缺失保持未知，部分字段缺失不当作零。不读取本地价格表；错误展示和落库前脱敏。日志记录 provider/model/protocol/profile revision，不记录提示词和密钥。
- 验证使用离线协议、禁止 SDK 导入的子进程、真实本机连接取消及独立评估；不等于所有厂商/模型已经实网认证。详见[实现方案](../design/shared-lightweight-provider-design.md)。

## Agent 执行

- `Agent` 表示一次运行；`start()` 与 `run_sync()` 共用原子启动登记，不可重用。下一次运行创建新的 Agent 和上下文。`is_running` 覆盖同步执行及结算；`wait()` 在结算后返回，执行线程应读取 `result`，不能等待自身。
- `AgentLoop` 管理同步状态机及只读工具线程池。Qt 的 `AgentThread` 在 QThread 上调用 `Agent.run_sync()`。外观层发布结果快照、完成 Trace、发送一次完整 `on_done`，回调异常也会释放等待者。
- `result.messages` 保留输入前缀，包含最终 assistant 答复及服务商元数据；消费方不要再次追加 `answer`。取消或失败时未闭合的工具组只是部分执行证据，不可当作已完成组重放。
- 每次正常请求和收尾请求都经过 `RequestPreparer`，收尾始终禁用工具。旧 `before_turn` 仅运行一次，返回值只影响初始请求视图。桌面工厂为每次运行创建独立 `ConsolidatingRequestPreparer`，不修改权威历史，按源内容指纹复用摘要并去重归档。
- 压缩固定保留 system/developer 指令、最近用户输入和最新完整工具组，保留下来的消息不丢服务商扩展字段和图片。预算包含工具 schema 及序列化服务商字段；图片 token 消耗仍取决于服务商。必留内容无法满足压缩预算时明确报错。摘要期间取消会关闭流，不再进行后续归档或模型请求。
- 不可变 `ExecutionPolicy` 管理轮数、并发数、失败阈值，默认仍为 10 轮、4 并发、5 次失败。写工具仍形成串行屏障；执行门禁和重试继续由工具适配器负责。详见[重构方案](../design/agent-loop-refactor.md)。

## 主题

- 无已保存主题时默认使用「经典白」。白色内容区、浅灰侧栏和状态指示都采用灰阶配色。
- 应用和 Fluent 控件共享字体回退链。Windows 使用轮廓抗锯齿并关闭 hinting，让分数缩放下的细斜笔保持清晰。富文本可以用 Segoe UI Variable Text 的字重轴调整常规拉丁字母。保留显式选用的字体和用户设置的字号。
- FluentWindow 可能在控件构造完成后重新应用内部样式。
- QTextEdit 的前景色有时需要在焦点变化时重新加固。
- QPlainTextEdit 不支持 `setTextColor`；使用 Text 调色板和语法高亮器。获焦时修改字符格式可能触发 `textChanged`，导致笔记修改时间误更新。
- 主题感知的高亮应使用半透明叠加，而不是单一固定颜色。
- 普通、悬停、按下、禁用状态都要成对设置前景和背景。彩色文字使用 `theme_text_color`，实色按钮使用 `contrasting_text`；适合装饰的强调色未必适合直接显示文字。
- 截图工具栏和 AI 菜单使用同一套固定深色配色，OCR 跟随应用主题。原生菜单使用 `menu_stylesheet`，原生状态标签使用 `set_text_role`，使后续主题切换也能更新颜色。

## 嵌入式对话框

嵌入式设置页使用 `app.ui.message_boxes` 中的主题化 Qt 确认框。qfluentwidgets 的 `MessageBox` 要求 parent 是顶层窗口，在堆叠面板（stacked panel）内使用时会阻塞交互。确认按钮显示实际动作，默认选择取消。

## 启动

主窗口先显示轻量外壳，不再在启动时预热 OCR 或加载基于 WebEngine 的 Markdown 编辑器。首次请求 OCR 或图片文字提取时，RapidOCR 在独立的私有进程中启动。首次进入笔记页时创建编辑器并加载笔记库。主窗口没有已保存尺寸时按屏幕可用区域最大化，并恢复已保存的尺寸和最大化状态。Canvas 画布库留在主窗口，打开画布时再按需把编辑器加载到该页面。

## 拖动排序

当两个 Qt 列表控件行为不一致时，先对比它们的事件重写差异，再考虑增加绘制或拖动逻辑。尽量使用原生的 `InternalMove`，并在可行时从 model 的行移动结果中持久化顺序。

## 截图 AI

截图 OCR 与截图送模型的视觉分析是两条独立路径：

- OCR 在本地进行，从像素中提取文字。
- 视觉分析将图片内容发送给所选模型（前提是该模型被配置为具备视觉能力）。

截图 AI 的完整流程见 [screenshot-ai.md](screenshot-ai.md)。
