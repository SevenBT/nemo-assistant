# Architecture Report

## Repository Information

**Repository Name:** assistant

**Technology Stack:**

- Node.js
- Python

---

## Executive Summary

[//]: # (summary:start)

A local-first Windows desktop AI assistant for chat, Markdown notes, screenshots, stickies, canvas editing and scheduled tools.

The model of Nemo Assistant describes 2 containers, 2 data stores, 2 external systems, 2 people, 7 relationships and 2 key flows.

[//]: # (summary:end)

The automated dependency checks found 1 concern(s).

---

[//]: # (c4:start)

## Architecture overview

Nemo Assistant is a local-first Windows desktop application. Its PyQt6 shell composes a protocol-driven Agent, provider-neutral LLM gateway, built-in tools and feature runtimes for chat, notes, screenshots, stickies and canvas editing. SQLite stores indexes and observations, while the Markdown Vault remains the file-backed source for notes. A separate nemo-eval CLI validates the production package through offline and live suites.

### Findings

- The desktop runtime has a broad local capability surface because command execution, file tools, web search, scheduling and provider calls are all reachable from the Agent tool registry (`app/desktop/runtime.py:1-126`, `app/tools/registry.py:1-80`).
- Notes span SQLite indexes and a Markdown Vault, so note writes and recovery depend on coordination across two local resources (`app/storage/note_manager.py:1-80`, `app/storage/markdown_vault.py:1-40`).
- The packaged application keeps mutable state under the user data directory while bundled WebEngine and Drawnix resources remain read-only (`app/config/runtime_paths.py:1-100`, `Nemo_Assistant.spec:1-80`).

### Recommendations

- Keep the DesktopRuntime as the composition root and make each feature runtime expose a narrow lifecycle and service interface.
- Maintain the Vault and SQLite operation journal when adding note mutations or migrations.
- Run the strict C4 model coverage check in CI whenever the repository structure or provider list changes.

## Architecture (C4 model)

A local-first Windows desktop AI assistant for chat, Markdown notes, screenshots, stickies, canvas editing and scheduled tools.

### Diagram key

What the shapes and lines in the diagrams below mean.

| Symbol | Meaning |
|---|---|
| Dark blue rounded box | **Person** — a user or a role outside the system. |
| Blue box (Level 1) | **Software system** — the system this report describes. |
| Blue box | **Container** — an application or service that runs on its own. |
| Blue cylinder | **Data store** — a database, cache or queue. |
| Light blue box | **Component** — a module, package or namespace inside one container. |
| Pale dashed box | Used by most of the other components, drawn in another part of the same view, or shared with another container and drawn once in a shared-libraries view. |
| Grey box | **External system** — run by someone else. |
| Dashed grey outline | The system or the container the diagram is about. |
| Solid arrow | A dependency or a call, labelled with what it does and the technology it uses. |

### Level 1: System context

> This diagram did not render to an image (tool-error: 'mmdc' is not recognized as an internal or external command,). The Mermaid source is below.

```mermaid
---
title: "Nemo Assistant · System context"
---
flowchart TB
    desktop_user("Desktop user<br/>[Person]<br/>Uses the floating assistant, local<br/>notes and optional provider-backed<br/>AI features.")
    evaluation_maintainer("Evaluation maintainer<br/>[Person]<br/>Runs offline and live evaluation<br/>suites against the assistant<br/>contracts.")
    system["Nemo Assistant<br/>[Software System]<br/>A local-first Windows desktop AI<br/>assistant for chat, Markdown<br/>notes, screenshots, stickies,<br/>canvas editing and scheduled<br/>tools."]
    ext_llm_providers["Configured LLM providers<br/>[Software System]<br/>Provider APIs selected by the user<br/>for chat, note assistance, canvas<br/>assistance and other model-backed<br/>workflows."]
    ext_search_providers["Configured web search providers<br/>[Software System]<br/>Optional search and page-fetch<br/>services used by the built-in web<br/>search tool."]
    desktop_user -->|"Uses chat, notes,<br/>screenshots, canvas and<br/>local tools through<br/>[Qt desktop UI]"| system
    evaluation_maintainer -->|"Runs evaluation suites with<br/>[CLI]"| system
    system -->|"Sends model requests through<br/>[HTTPS, provider adapters]"| ext_llm_providers
    system -->|"Sends optional search<br/>requests through<br/>[HTTPS, httpx]"| ext_search_providers
    classDef person fill:#08427b,stroke:#052e56,color:#ffffff
    classDef container fill:#1168bd,stroke:#0b4884,color:#ffffff
    classDef system fill:#1168bd,stroke:#0b4884,color:#ffffff
    classDef component fill:#85bbf0,stroke:#5d82a8,color:#000000
    classDef external fill:#999999,stroke:#6b6b6b,color:#ffffff
    classDef shared fill:#dbe9f6,stroke:#5d82a8,color:#000000,stroke-dasharray:4 3
    class desktop_user,evaluation_maintainer person
    class system system
    class ext_llm_providers,ext_search_providers external
```

### Level 2: Containers

> This diagram did not render to an image (tool-error: 'mmdc' is not recognized as an internal or external command,). The Mermaid source is below.

```mermaid
---
title: "Nemo Assistant · Containers"
---
flowchart TB
    desktop_user("Desktop user<br/>[Person]<br/>Uses the floating assistant, local<br/>notes and optional provider-backed<br/>AI features.")
    evaluation_maintainer("Evaluation maintainer<br/>[Person]<br/>Runs offline and live evaluation<br/>suites against the assistant<br/>contracts.")
    subgraph boundary["Nemo Assistant [Software System]"]
        nemo_desktop["Nemo Assistant desktop<br/>[Container: Python, PyQt6, Qt WebEngine]<br/>The Windows desktop application<br/>that composes the Agent core,<br/>provider gateway, built-in tools,<br/>notes, screenshots, canvas and<br/>local persistence."]
        nemo_eval["nemo-eval<br/>[Container: Python, CLI]<br/>An independent evaluator that<br/>validates assistant behavior<br/>through offline and live suites."]
        db_sqlite[("SQLite application databases<br/>[Container: SQLite]<br/>Local SQLite databases for notes,<br/>memories, sticky state and trace<br/>observations.")]
        store_markdown_vault[("Markdown Vault<br/>[Container: Markdown files and attachments]<br/>The user-selected file-backed note<br/>source, including Markdown bodies,<br/>attachments and trash state.")]
    end
    ext_llm_providers["Configured LLM providers<br/>[Software System]<br/>Provider APIs selected by the user<br/>for chat, note assistance, canvas<br/>assistance and other model-backed<br/>workflows."]
    ext_search_providers["Configured web search providers<br/>[Software System]<br/>Optional search and page-fetch<br/>services used by the built-in web<br/>search tool."]
    desktop_user -->|"Uses chat, notes,<br/>screenshots, canvas and<br/>local tools through<br/>[Qt desktop UI]"| nemo_desktop
    evaluation_maintainer -->|"Runs evaluation suites with<br/>[CLI]"| nemo_eval
    nemo_eval -->|"Exercises assistant<br/>contracts through an<br/>independent evaluation<br/>adapter<br/>[Python package and offline client]"| nemo_desktop
    nemo_desktop -->|"Stores notes, memories,<br/>sticky state, sessions and<br/>traces in<br/>[sqlite3]"| db_sqlite
    nemo_desktop -->|"Reads and atomically updates<br/>Markdown notes and<br/>attachments in<br/>[Local filesystem]"| store_markdown_vault
    nemo_desktop -->|"Sends model requests through<br/>[HTTPS, provider adapters]"| ext_llm_providers
    nemo_desktop -->|"Sends optional search<br/>requests through<br/>[HTTPS, httpx]"| ext_search_providers
    classDef person fill:#08427b,stroke:#052e56,color:#ffffff
    classDef container fill:#1168bd,stroke:#0b4884,color:#ffffff
    classDef system fill:#1168bd,stroke:#0b4884,color:#ffffff
    classDef component fill:#85bbf0,stroke:#5d82a8,color:#000000
    classDef external fill:#999999,stroke:#6b6b6b,color:#ffffff
    classDef shared fill:#dbe9f6,stroke:#5d82a8,color:#000000,stroke-dasharray:4 3
    class desktop_user,evaluation_maintainer person
    class nemo_desktop,nemo_eval,db_sqlite,store_markdown_vault container
    class ext_llm_providers,ext_search_providers external
    style boundary fill:none,stroke:#444444,stroke-dasharray:6 4
```

| Container | Technology | Responsibility | Code |
|---|---|---|---|
| **Nemo Assistant desktop** (container) | Python, PyQt6, Qt WebEngine | The Windows desktop application that composes the Agent core, provider gateway, built-in tools, notes, screenshots, canvas and local persistence. | — |
| **nemo-eval** (container) | Python, CLI | An independent evaluator that validates assistant behavior through offline and live suites. | `evals` |
| **SQLite application databases** (data store) | SQLite | Local SQLite databases for notes, memories, sticky state and trace observations. | — |
| **Markdown Vault** (data store) | Markdown files and attachments | The user-selected file-backed note source, including Markdown bodies, attachments and trash state. | — |

### Level 3: Components

For each container: the modules it is built from (when it has several), then the code structure inside them (packages or namespaces and the imports between them).

#### nemo-eval

> This diagram did not render to an image (tool-error: 'mmdc' is not recognized as an internal or external command,). The Mermaid source is below.

```mermaid
---
title: "nemo-eval"
---
flowchart TB
    subgraph boundary["nemo-eval [Container]"]
        nemo_assistant["nemo-assistant<br/>[Component]<br/>Production package surface<br/>exercised by evaluation adapters."]
        nemo_eval["nemo-eval<br/>[Component]<br/>Evaluation CLI, suites, validators<br/>and result reporting."]
    end
    nemo_eval --> nemo_assistant
    db_sqlite[("SQLite application databases<br/>[Container: SQLite]<br/>Local SQLite databases for notes,<br/>memories, sticky state and trace<br/>observations.")]
    nemo_assistant -->|"Uses"| db_sqlite
    nemo_eval -->|"Uses"| db_sqlite
    ext_llm_providers["Configured LLM providers<br/>[Software System]<br/>Provider APIs selected by the user<br/>for chat, note assistance, canvas<br/>assistance and other model-backed<br/>workflows."]
    nemo_assistant -->|"Uses"| ext_llm_providers
    ext_search_providers["Configured web search providers<br/>[Software System]<br/>Optional search and page-fetch<br/>services used by the built-in web<br/>search tool."]
    nemo_assistant -->|"Uses"| ext_search_providers
    nemo_assistant -->|"Uses"| ext_llm_providers
    nemo_assistant -->|"Uses"| ext_llm_providers
    nemo_assistant -->|"Uses"| ext_search_providers
    nemo_assistant -->|"Uses"| ext_search_providers
    nemo_assistant -->|"Uses"| ext_llm_providers
    nemo_assistant -->|"Uses"| ext_llm_providers
    nemo_assistant -->|"Uses"| ext_search_providers
    nemo_assistant -->|"Uses"| ext_search_providers
    nemo_assistant -->|"Uses"| ext_llm_providers
    nemo_assistant -->|"Uses"| ext_llm_providers
    nemo_assistant -->|"Uses"| ext_search_providers
    nemo_assistant -->|"Uses"| ext_llm_providers
    nemo_assistant -->|"Uses"| ext_search_providers
    nemo_assistant -->|"Uses"| ext_search_providers
    evaluation_maintainer("Evaluation maintainer<br/>[Person]<br/>Runs offline and live evaluation<br/>suites against the assistant<br/>contracts.")
    evaluation_maintainer -->|"Runs evaluation suites with<br/>[CLI]"| boundary
    nemo_desktop["Nemo Assistant desktop<br/>[Container: Python, PyQt6, Qt WebEngine]<br/>The Windows desktop application<br/>that composes the Agent core,<br/>provider gateway, built-in tools,<br/>notes, screenshots, canvas and<br/>local persistence."]
    boundary -->|"Exercises assistant<br/>contracts through an<br/>independent evaluation<br/>adapter<br/>[Python package and offline client]"| nemo_desktop
    classDef person fill:#08427b,stroke:#052e56,color:#ffffff
    classDef container fill:#1168bd,stroke:#0b4884,color:#ffffff
    classDef system fill:#1168bd,stroke:#0b4884,color:#ffffff
    classDef component fill:#85bbf0,stroke:#5d82a8,color:#000000
    classDef external fill:#999999,stroke:#6b6b6b,color:#ffffff
    classDef shared fill:#dbe9f6,stroke:#5d82a8,color:#000000,stroke-dasharray:4 3
    class nemo_assistant,nemo_eval component
    class db_sqlite,nemo_desktop container
    class ext_llm_providers,ext_search_providers external
    class evaluation_maintainer person
    style boundary fill:none,stroke:#444444,stroke-dasharray:6 4
```

### Level 4: Code

The classes and interfaces of the key components: inheritance, implemented interfaces, dependencies inside the component and public methods. Boxes marked external live in another component.

#### nemo-eval · nemo-assistant

Production package surface exercised by evaluation adapters.

> Sources: NoteManager → `app/storage/note_manager.py:48`, BuiltinTool → `app/tools/base.py:44`, AgentContext → `app/agent/agent_context.py:34`, DesktopRuntime → `app/desktop/runtime.py:26`, LLMGateway → `app/llm/llm_gateway.py:277`, ThemedDialog → `app/ui/style.py:860`, ToolRegistry → `app/tools/registry.py:161`, MainWindow → `app/ui/main_window.py:76`, AgentHook → `app/agent/agent_hooks.py:111`, CanvasDocumentStore → `app/storage/canvas_store.py:45`, _Schema → `app/tools/schema.py:31`, MemoryManager → `app/storage/memory_manager.py:13`
> Not drawn: 354 more types (ActionEditor, AfterIterationContext, Agent, AgentCallbacks, AgentLoop, AgentThread, AnchorRail, ApiPage, AppConfig, AppearancePage, …)
> This diagram did not render to an image (tool-error: 'mmdc' is not recognized as an internal or external command,). The Mermaid source is below.

```mermaid
---
title: "nemo-eval · nemo-assistant"
config:
  class:
    hideEmptyMembersBox: true
---
classDiagram
    direction LR
    class NoteManager {
        +vault_dir() Path
        +serialized_vault_access()
        +note_file_path(note_id) Path | None
        +note_asset_directory(note_id) Path | None
        +add_note_attachment(note_id, data, filename) str
        +get_by_path(path) Note | None
        +duplicate(note_id, title) Note | None
        +set_vault_dir(path) None
        …(38 more)
    }
    class BuiltinTool {
        <<abstract>>
        +name() str
        +description() str
        +parameters() dict[str, Any]
        +execute(params) dict[str, Any]
        +execute_with_cancellation(params, cancel_token) dict[str, Any]
        +read_only() bool
        +retry_safe() bool
        +enabled() bool
        …(6 more)
    }
    class AgentContext {
        <<record>>
        +composite_hook() CompositeHook | None
        +is_cancelled() bool
        +cancel() None
    }
    class DesktopRuntime {
        +create() DesktopRuntime
        +initialize_tools(confirm_action, note_created, scheduler_result, canvas_conversion) None
        +start() None
        +close() None
    }
    class LLMGateway {
        +close() None
        +chat_stream(messages, tools, cancel_token, trace_id, seq, stream_timeout) Iterator[dict]
    }
    class ThemedDialog {
        +showEvent(event) None
    }
    class ToolRegistry {
        +register(tool) None
        +unregister(name) None
        +get(name) BuiltinTool | None
        +get_all() list[BuiltinTool]
        +get_enabled() list[BuiltinTool]
        +get_openai_functions() list[dict[str, Any]]
        +apply_saved_states(states) None
        +seed_default_off(names, states) dict[str, bool]
        …(4 more)
    }
    class MainWindow {
        +prepare_first_show(timeout_ms) None
        +eventFilter(watched, event)
        +showEvent(e)
        +resizeEvent(e)
        +is_maximized() bool
        +nativeEvent(eventType, message)
        +moveEvent(event)
        +enterEvent(event)
        …(4 more)
    }
    class AgentHook {
        +before_execute_tools(ctx) list[ToolDecision] | None
        +before_turn(ctx) list[dict[str, Any]] | None
        +after_iteration(ctx) None
    }
    class CanvasDocumentStore {
        +create(title, elements, conversation) CanvasDocument
        +list_documents() list[CanvasDocument]
        +get(document_id) CanvasDocument | None
        +load(document_id) CanvasDocument | None
        +save(document) CanvasDocument
        +rename(document_id, title) CanvasDocument
        +delete(document_id) bool
        +load_thumbnail(document_id) bytes | None
        …(2 more)
    }
    class Schema["_Schema"] {
        +to_dict() dict[str, Any]
    }
    class MemoryManager {
        +add(content, category, scope, session_id, importance, source) Memory
        +update(memory_id, content, category, importance, is_processed) bool
        +delete(memory_id) bool
        +get_by_id(memory_id) Optional[Memory]
        +get_global(category) list[Memory]
        +get_for_session(session_id) list[Memory]
        +get_context_memories(session_id) list[Memory]
        +get_unprocessed_archives() list[Memory]
        …(4 more)
    }
    class QDialog {
        <<external>>
    }
    class FluentWindow {
        <<external>>
    }
    AgentContext ..> AgentHook
    AgentContext ..> LLMGateway
    AgentContext ..> ToolRegistry
    DesktopRuntime ..> CanvasDocumentStore
    DesktopRuntime ..> LLMGateway
    DesktopRuntime ..> MemoryManager
    DesktopRuntime ..> NoteManager
    DesktopRuntime ..> ToolRegistry
    QDialog <|-- ThemedDialog
    FluentWindow <|-- MainWindow
    MainWindow ..> DesktopRuntime
    MainWindow ..> NoteManager
    style NoteManager fill:#85bbf0,stroke:#5d82a8,color:#000000
    style BuiltinTool fill:#85bbf0,stroke:#5d82a8,color:#000000
    style AgentContext fill:#85bbf0,stroke:#5d82a8,color:#000000
    style DesktopRuntime fill:#85bbf0,stroke:#5d82a8,color:#000000
    style LLMGateway fill:#85bbf0,stroke:#5d82a8,color:#000000
    style ThemedDialog fill:#85bbf0,stroke:#5d82a8,color:#000000
    style ToolRegistry fill:#85bbf0,stroke:#5d82a8,color:#000000
    style MainWindow fill:#85bbf0,stroke:#5d82a8,color:#000000
    style AgentHook fill:#85bbf0,stroke:#5d82a8,color:#000000
    style CanvasDocumentStore fill:#85bbf0,stroke:#5d82a8,color:#000000
    style Schema fill:#85bbf0,stroke:#5d82a8,color:#000000
    style MemoryManager fill:#85bbf0,stroke:#5d82a8,color:#000000
    style QDialog fill:#dbe9f6,stroke:#5d82a8,color:#000000,stroke-dasharray:4 3
    style FluentWindow fill:#dbe9f6,stroke:#5d82a8,color:#000000,stroke-dasharray:4 3
```

#### nemo-eval · nemo-eval

Evaluation CLI, suites, validators and result reporting.

> Sources: IsolatedCheckpoints → `evals/src/nemo_eval/adapters/nemo.py:36`, Budget → `evals/src/nemo_eval/budget.py:41`, HeadlessImports → `evals/src/nemo_eval/worker.py:10`, PromptConfig → `evals/src/nemo_eval/adapters/nemo.py:49`, ScriptedGateway → `evals/src/nemo_eval/adapters/nemo.py:16`, Suite → `evals/src/nemo_eval/suites.py:13`
> This diagram did not render to an image (tool-error: 'mmdc' is not recognized as an internal or external command,). The Mermaid source is below.

```mermaid
---
title: "nemo-eval · nemo-eval"
config:
  class:
    hideEmptyMembersBox: true
---
classDiagram
    direction LR
    class IsolatedCheckpoints {
        +save(session_id, snapshot)
        +clear(session_id)
    }
    class Budget {
        +reserve(profile)
    }
    class HeadlessImports {
        +find_spec(fullname, path, target)
    }
    class PromptConfig {
        +get(key)
    }
    class ScriptedGateway {
        +chat_stream(messages, tools, kwargs)
    }
    class Suite {
        <<record>>
    }
    class MetaPathFinder {
        <<external>>
    }
    MetaPathFinder <|-- HeadlessImports
    style IsolatedCheckpoints fill:#85bbf0,stroke:#5d82a8,color:#000000
    style Budget fill:#85bbf0,stroke:#5d82a8,color:#000000
    style HeadlessImports fill:#85bbf0,stroke:#5d82a8,color:#000000
    style PromptConfig fill:#85bbf0,stroke:#5d82a8,color:#000000
    style ScriptedGateway fill:#85bbf0,stroke:#5d82a8,color:#000000
    style Suite fill:#85bbf0,stroke:#5d82a8,color:#000000
    style MetaPathFinder fill:#dbe9f6,stroke:#5d82a8,color:#000000,stroke-dasharray:4 3
```

### Key flows

How a request moves through the system, step by step.

#### User sends a chat turn

The desktop runtime builds a prompt, executes the Agent and records the result.

> This diagram did not render to an image (tool-error: 'mmdc' is not recognized as an internal or external command,). The Mermaid source is below.

```mermaid
---
title: "User sends a chat turn"
---
sequenceDiagram
    actor desktop_user as Desktop user
    participant nemo_desktop as Nemo Assistant desktop
    participant ext_llm_providers as Configured LLM providers
    participant db_sqlite as SQLite application databases
    desktop_user->>nemo_desktop: Submits a prompt in the chat page [Qt signal]
    nemo_desktop->>nemo_desktop: Starts an Agent worker with scoped tools and a prompt [AgentThread]
    nemo_desktop->>nemo_desktop: Streams the model request [ModelStream]
    nemo_desktop->>ext_llm_providers: Calls the configured provider adapter [HTTPS]
    nemo_desktop->>db_sqlite: Writes trace and usage observations [SQLite]
    nemo_desktop-->>nemo_desktop: Streams assistant text and tool status to the chat page
```

##### Scenario: Assistant reply completes

Given: the configured provider returns a complete stream

> This diagram did not render to an image (tool-error: 'mmdc' is not recognized as an internal or external command,). The Mermaid source is below.

```mermaid
---
title: "User sends a chat turn · Assistant reply completes"
---
sequenceDiagram
    participant nemo_desktop as Nemo Assistant desktop
    participant db_sqlite as SQLite application databases
    nemo_desktop->>nemo_desktop: Starts a request with session messages and scoped tools<br/>dict {session_id, api_messages, scoped_tools}
    nemo_desktop->>nemo_desktop: Streams normalized model events
    nemo_desktop->>db_sqlite: Persists trace records<br/>INSERT traces.db (file)
    nemo_desktop-->>nemo_desktop: Returns the completed assistant message
```

| # | From → To | Payload (type and key fields) | Stored in | Evidence |
|---|---|---|---|---|
| 1 | nemo-desktop → nemo-desktop | `dict {session_id, api_messages, scoped_tools}` | — | app/ui/chat_session_controller.py:420-455 |
| 2 | nemo-desktop → nemo-desktop | — | — | app/agent/agent.py:1-80 |
| 3 | nemo-desktop → db-sqlite | — | `INSERT traces.db (file)` | app/observability/trace_store.py:30-35, app/observability/trace_store.py:110-150 |
| 4 | nemo-desktop → nemo-desktop | — | — | app/ui/chat_session_controller.py:470-530 |

##### Scenario: Provider request fails

Given: the provider returns a retryable or terminal error

> This diagram did not render to an image (tool-error: 'mmdc' is not recognized as an internal or external command,). The Mermaid source is below.

```mermaid
---
title: "User sends a chat turn · Provider request fails"
---
sequenceDiagram
    participant nemo_desktop as Nemo Assistant desktop
    participant ext_llm_providers as Configured LLM providers
    nemo_desktop->>nemo_desktop: Requests a model stream
    nemo_desktop->>ext_llm_providers: Receives a provider error
    nemo_desktop-->>nemo_desktop: Returns a normalized failure event after retry policy
    nemo_desktop-->>nemo_desktop: Shows the failed turn and keeps the session available
```

#### User edits a Markdown note

The notes feature loads a file-backed note, renders it in WebEngine and synchronizes the index.

> This diagram did not render to an image (tool-error: 'mmdc' is not recognized as an internal or external command,). The Mermaid source is below.

```mermaid
---
title: "User edits a Markdown note"
---
sequenceDiagram
    actor desktop_user as Desktop user
    participant nemo_desktop as Nemo Assistant desktop
    participant store_markdown_vault as Markdown Vault
    participant db_sqlite as SQLite application databases
    desktop_user->>nemo_desktop: Opens the notes workspace and selects a note [Qt desktop UI]
    nemo_desktop->>store_markdown_vault: Reads the Markdown body and attachment metadata [MarkdownVault]
    nemo_desktop->>db_sqlite: Reads the indexed note and folder metadata [SQLite]
    desktop_user->>nemo_desktop: Commits an edit from the Markdown editor [QWebChannel]
    nemo_desktop->>store_markdown_vault: Atomically writes the updated Markdown file [Atomic filesystem replace]
    nemo_desktop->>db_sqlite: Updates the note index and revision state [SQLite]
```

##### Scenario: Note edit is saved

Given: the vault file and SQLite transaction both complete

> This diagram did not render to an image (tool-error: 'mmdc' is not recognized as an internal or external command,). The Mermaid source is below.

```mermaid
---
title: "User edits a Markdown note · Note edit is saved"
---
sequenceDiagram
    participant nemo_desktop as Nemo Assistant desktop
    participant store_markdown_vault as Markdown Vault
    participant db_sqlite as SQLite application databases
    nemo_desktop->>store_markdown_vault: Writes the Markdown content<br/>str {content}
    nemo_desktop->>db_sqlite: Updates indexed note metadata<br/>UPDATE notes (table)
```

| # | From → To | Payload (type and key fields) | Stored in | Evidence |
|---|---|---|---|---|
| 1 | nemo-desktop → store-markdown-vault | `str {content}` | — | app/ui/notes_workspace.py:1900-2020 |
| 2 | nemo-desktop → db-sqlite | — | `UPDATE notes (table)` | app/storage/note_manager.py:1-80 |

##### Scenario: Note save needs recovery

Given: the file or index update fails

> This diagram did not render to an image (tool-error: 'mmdc' is not recognized as an internal or external command,). The Mermaid source is below.

```mermaid
---
title: "User edits a Markdown note · Note save needs recovery"
---
sequenceDiagram
    participant nemo_desktop as Nemo Assistant desktop
    participant store_markdown_vault as Markdown Vault
    nemo_desktop->>store_markdown_vault: Attempts the atomic file write
    store_markdown_vault-->>nemo_desktop: Returns a save error
    nemo_desktop-->>nemo_desktop: Shows the recovery or conflict state
```

### Deployment

#### CI and hosting files

- **GitHub Actions**: `.github/workflows/package-windows.yml`, `.github/workflows/tests.yml`

### Configuration

Config files: `.github/ISSUE_TEMPLATE/config.yml`

| Variable | Default | Used by | Declared in |
|---|---|---|---|
| `GH_TOKEN` | — | nemo-eval | `artifacts/release-v0.3.0-build/github_api.py:19` |
| `GITHUB_TOKEN` | — | nemo-eval | `artifacts/release-v0.3.0-build/github_api.py:19` |
| `LITELLM_LOCAL_MODEL_COST_MAP` | — | nemo-eval | `artifacts/lightweight_memory_probe.py:57`, `artifacts/memory_breakdown_probe.py:55` |
| `QT_QPA_PLATFORM` | — | nemo-eval | `artifacts/lightweight_memory_probe.py:56`, `artifacts/memory_breakdown_probe.py:54`, `work/selection-custom-actions-smoke.py:2` |
| `QT_SCALE_FACTOR` | — | nemo-eval | `artifacts/font-rendering/compare.py:43`, `work/selection-toolbar-refinement.py:3` |

### Technology inventory

Runtime, frameworks and key libraries declared in each container's build files.

| Container | Declared |
|---|---|
| **nemo-eval** | `Python >=3.12`, `httpx>=0.25.0`, `tiktoken>=0.5.0`, `nemo-assistant`, `jsonschema>=4.23` |

### Assumptions

Not backed by code evidence; confirm with the team:

- **Desktop user**: Uses the floating assistant, local notes and optional provider-backed AI features.
- **desktop-user → nemo-desktop**: Uses chat, notes, screenshots, canvas and local tools through

### C4 files

- [c4-context.mmd](c4-context.mmd)
- [c4-container.mmd](c4-container.mmd)
- [c4-component-nemo-eval.mmd](c4-component-nemo-eval.mmd)
- [c4-flow-chat-turn.mmd](c4-flow-chat-turn.mmd)
- [c4-flow-note-edit.mmd](c4-flow-note-edit.mmd)
- [c4-code-nemo-eval-nemo-assistant.mmd](c4-code-nemo-eval-nemo-assistant.mmd)
- [c4-code-nemo-eval-nemo-eval.mmd](c4-code-nemo-eval-nemo-eval.mmd)
- [c4-facts.json](c4-facts.json)
- [c4-model.json](c4-model.json)

[//]: # (c4:end)

---

## Architectural Observations

### Strengths

[//]: # (strengths:start)

- Every container, data store and external system found in the code is in the model.
- Every container says what it is responsible for.
- Every component says what it does.
- The model names who the system is for: Desktop user and Evaluation maintainer.
- 2 key flows are written down end to end: User sends a chat turn and User edits a Markdown note.
- Every container and external system points at the code that proves it.
- No circular project references.

[//]: # (strengths:end)

### Concerns

- More than one project file uses the name: icons.

---

## Recommendations

- Give every project a unique name.

---

## Appendix: Project Dependency Graph

Every project or module and every reference between them, tests included. The automated checks above (cycles, stray projects, untested projects) are based on this graph.

**Solutions / build roots:** none found

**Project folders:** drawnix/assets/canvas-catalog, frontend, resources/drawnix-adapter/catalog

<details>
<summary>Full dependency graph</summary>

```mermaid
---
title: "assistant · Project dependency graph"
---
graph TD
    nemo_assistant["nemo-assistant"]
    nemo_eval["nemo-eval"]
    subgraph group_drawnix_assets_canvas_catalog["drawnix/assets/canvas-catalog"]
        icons__drawnix_assets_canvas_catalog_icons_package_json["icons (drawnix/assets/canvas-catalog/icons/package.json)"]
    end
    subgraph group_frontend["frontend"]
        nemo_note_editor["nemo-note-editor"]
    end
    subgraph group_resources_drawnix_adapter_catalog["resources/drawnix-adapter/catalog"]
        icons__resources_drawnix_adapter_catalog_icons_package_json["icons (resources/drawnix-adapter/catalog/icons/package.json)"]
    end
    nemo_eval --> nemo_assistant
```

</details>

### Components

| Project | Ecosystem | Folder | Kind | Depends on | Used by |
|---|---|---|---|---|---|
| icons (drawnix/assets/canvas-catalog/icons/package.json) | Node.js | drawnix/assets/canvas-catalog | production | 0 | 0 |
| icons (resources/drawnix-adapter/catalog/icons/package.json) | Node.js | resources/drawnix-adapter/catalog | production | 0 | 0 |
| nemo-assistant | Python | - | production | 0 | 1 |
| nemo-eval | Python | - | production | 1 | 0 |
| nemo-note-editor | Node.js | frontend | production | 0 | 0 |

### Dependency Analysis

### icons (drawnix/assets/canvas-catalog/icons/package.json)
- no project references

### icons (resources/drawnix-adapter/catalog/icons/package.json)
- no project references

### nemo-assistant
- no project references
- used by nemo-eval

### nemo-eval
- depends on nemo-assistant

### nemo-note-editor
- no project references

---

## Generated Artifacts

- C4 diagrams: listed under Architecture (C4 model) above
- [Mermaid source](dependency-graph.mmd)
- [Dependency data (JSON)](dependency-graph.json)
- [Repository scan (JSON)](repository-scan.json)
- [Summary (JSON)](summary.json)

---

## Report Metadata

- Generated By: architecture-skills plugin, c4-diagrams skill
- Generator Version: 3.7.0
- Source: https://github.com/ythalorossy/architecture-skills

