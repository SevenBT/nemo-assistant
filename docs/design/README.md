# Design & Implementation Notes

Internal design proposals and implementation write-ups, kept for contributors who
want the background behind specific features. These are working notes (mostly in
Chinese) and are **not** part of the polished user documentation in
[`docs/en`](../en) / [`docs/zh`](../zh). Some describe planned work rather than
shipped behavior — check each document's header.

| Document | Topic |
| --- | --- |
| [edge-snap-width-threshold](edge-snap-width-threshold.md) | Edge-snap width threshold feature |
| [edge-snap-width-implementation](edge-snap-width-implementation.md) | Edge-snap implementation summary |
| [file-upload-implementation](file-upload-implementation.md) | Drag-and-drop file upload implementation |
| [memory-module-design](memory-module-design.md) | Long-term memory module design |
| [memory-optimization-plan](memory-optimization-plan.md) | Runtime memory measurement and staged optimization proposal — not implemented |
| [drawnix-canvas-module-plan](drawnix-canvas-module-plan.md) / [中文](drawnix-canvas-module-plan.zh-CN.md) | Drawnix canvas integration, AI editing and verification progress |
| [drawnix-canvas-ai-interaction-design.zh-CN](drawnix-canvas-ai-interaction-design.zh-CN.md) | Nemo Canvas natural-language creation, editing, layout and state synchronization design |
| [tool-injection-design.zh-CN](tool-injection-design.zh-CN.md) | Global core tools, page-scoped tool groups and on-demand schema discovery |
| [drawnix-static-resource-build](drawnix-static-resource-build.md) | Pinned Drawnix production resource build and bundle notes |
| [Drawnix host feasibility spike](../../spikes/drawnix-canvas-host/REPORT.md) | Phase 0 prototype results and remaining validation |
| [prd-model-settings](prd-model-settings.md) | Model settings & system prompt design |
| [security-eval-guide](security-eval-guide.md) | Observability / security / eval walkthrough |
| [evaluation-extraction-design](evaluation-extraction-design.md) | Evaluation extraction — implemented core, verification and supported scope |
| [agent-evaluation-release-design](agent-evaluation-release-design.md) | Separate offline regression and live-model release evaluation — implemented pipelines and design rationale |
| [agent-core-decoupling](agent-core-decoupling.md) | Agent dependency boundaries, explicit adapters and desktop composition — P1–P4 implemented |
| [agent-loop-refactor](agent-loop-refactor.md) | Pi-inspired loop, lifecycle, request context and execution policy separation — R1–R4 implemented |
| [local-rag-plan](local-rag-plan.md) | Local knowledge base (RAG) plan — design draft, not yet implemented |
| [current-codebase-improvement-plan](current-codebase-improvement-plan.md) | Current codebase improvement plan — review draft, no implementation yet |
| [workshop-advanced-generation-design](workshop-advanced-generation-design.md) | Deprecated historical design — Workshop and generated tools removed |
