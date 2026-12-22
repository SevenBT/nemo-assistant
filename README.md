# Nemo Assistant · Floating Desktop AI Assistant

<p align="center">
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/License-MIT-green.svg"></a>
  <img alt="Python" src="https://img.shields.io/badge/Python-3.12%2B-blue.svg">
  <img alt="Platform" src="https://img.shields.io/badge/Platform-Windows-0078D6.svg">
  <a href="https://github.com/SevenBT/nemo-assistant/actions/workflows/tests.yml"><img alt="Tests" src="https://github.com/SevenBT/nemo-assistant/actions/workflows/tests.yml/badge.svg"></a>
  <img alt="GUI" src="https://img.shields.io/badge/GUI-PyQt6%20%2B%20Fluent-8A2BE2.svg">
</p>

Nemo Assistant is a lightweight desktop assistant that brings **selection actions, screenshot OCR, Markdown notes, sticky notes, tool calling, and AI chat** into one local-first workflow.

It is not another chat window waiting for you to switch context. It is a set of small desktop actions that stay close to your work: translate while reading, polish while writing, capture and understand screen content, pin a quick sticky note, and let AI call tools, read notes, or save memories when needed.

> Built with **PyQt6 + Fluent Design**. Notes, memories, configuration, and conversations are stored locally by default. API keys are saved through the system keyring instead of plaintext config files.

[Chinese documentation](docs/README.zh-CN.md)

<p align="center">
  <img src="assets/screenshots/selection-demo.gif" alt="Nemo Assistant selection actions demo" width="860">
</p>

---

## Who It Is For

- People who switch between browsers, PDFs, IDEs, and chat apps and need quick translation, explanation, or rewriting.
- Users who want a local-first AI desktop assistant instead of moving every workflow into a web app.
- People who like Markdown notes, desktop stickies, global shortcuts, and lightweight toolboxes.
- Users who want AI to safely call local tools: read and write files, search the web, manage notes, save memories, and create reminders.

---

## Core Features

### ✏️ Selection Actions

Select text in any app, and Nemo Assistant shows an action bar near the cursor. You can:

- Explain, translate, polish, or fix grammar.
- Continue asking about the selected text in a temporary session.
- Save the selection to your note library.
- Rewrite the selected text in place and replace the original selection.

Selection capture uses UIA with a clipboard fallback: it reads directly when possible, injects `Ctrl+C` only when needed, and restores the clipboard afterward to avoid disrupting your workflow.

<p align="center">
  <img src="assets/screenshots/selection-toolbar.png" alt="Selection action bar" width="760">
</p>

After clicking Explain, a lightweight result card appears near the original text, so you do not need to copy the content into a separate chat window.

<p align="center">
  <img src="assets/screenshots/selection-explain.png" alt="Selection explanation result" width="760">
</p>

In **Settings → Selection**, manage built-in and custom buttons. Add an AI button with a name, an icon and a prompt, then choose **View result** or **Rewrite original**. Translation and grammar correction start as editable presets. Use `{text}` to place the selection in your prompt, or let the app append it automatically. Rewrite results can be previewed, edited and explicitly confirmed before replacing the original text; copying remains available if the source selection cannot be verified after editing.

The bar stays icon-only, with names on hover. Put buttons on the bar, in **More**, or hide them. Drag buttons or use the arrows to set their order; the app preserves that order and appends new buttons at the end. Continue Session and New Session bring the selection into Quick Sessions for follow-up questions.

<p align="center">
  <img src="assets/screenshots/select.png" alt="Selection button settings" width="760">
</p>

### ✂️ Screenshot + OCR

Press `Ctrl+Alt+A` to select an area of the screen, then recognize text, pin the image, or send it to AI:

- Recognize text locally with RapidOCR / ONNX Runtime.
- Drag across detected text to select and copy words or multi-line excerpts directly from the screenshot.
- Pin screenshots on the desktop as temporary visual references.
- Send screenshots directly to vision-capable models.
- Use the screenshot button in the top-right corner of the chat window; the entry point matches the main chat interface.

Screenshot support is built into the floating-window workflow rather than delegated to an external tool: one shortcut handles region selection, OCR, AI analysis, saving, or pinning.

<p align="center">
  <img src="assets/screenshots/screenshot-actions.png" alt="Screenshot quick actions" width="760">
</p>

### 📝 Notes & Stickies

- **Desktop stickies**: press `Ctrl+Alt+N` to create a floating sticky note, or click the sticky note icon next to Screenshot to search and manage stickies from any main view.
- **Notebook**: supports Markdown, folders, tags, keyword search, `[[wiki links]]`, and syntax highlighting.
- **Live Preview**: select **Notes** in the main window for an Obsidian-style workspace with a file tree, Markdown editor, and note-aware AI assistant.
- **AI collaboration**: chat can read and create notes, and important information can be saved as long-term memory.

The notes workspace stores each Markdown note as an editable `.md` file and keeps its attachments beside it in the vault. Choose or open the vault folder to move notes with a file manager or edit them in another Markdown editor. Stickies use SQLite and support rich text, images, local one-time/daily/weekly reminders, per-note appearance, collapse/lock/edge hiding, templates, and TXT/PNG export. Hidden stickies remain in the sticky note drawer. See the [sticky-note guide](docs/zh/sticky-notes.md).

### 🧰 Built-in Tools

Nemo can use built-in tools during conversations for web search and fetching, file operations, Python execution, notes, memory, reminders, scheduled tasks, multi-model consultation, and clipboard access. Manage tool availability in **Settings → Tools**.

<p align="center">
  <img src="assets/screenshots/toke.png" alt="Assistant capability overview in chat" width="860">
</p>

### 🧠 Observable Agent Runs

Nemo Assistant records the execution chain for each conversation turn, making debugging and review easier:

- LLM latency and token usage; provider-reported charges when available, with console links for known official endpoints. No local price estimates or user-maintained price tables.
- Tool call records.
- Security audit details.
- Editable, redacted diagnostic export with a preview before saving.

Automated tests for the independent [evaluation package](evals/README.md) run through pytest in CI, including headless production Agent scenarios. Real-model evaluation and judging are opt-in.

From the repository root, run `uv run --project evals --frozen nemo-eval evaluate`
for real-model tasks, automatic required judging and a final report after model setup.
Developers run `uv run --project evals --extra dev --frozen pytest evals/tests -q`
for automated code checks without model calls.

---

## Models & API

Models share a lightweight **httpx** connection pool and explicit wire codecs: Chat Completions, Responses, Claude Messages, and Cohere Chat v2. Provider profiles cover OpenAI, Anthropic, Gemini (OpenAI-compatible endpoint), DeepSeek, Qwen, Z.ai and Meta; custom compatible endpoints and Azure v1 resource endpoints are configurable. Select the API protocol in the model editor when needed. LiteLLM and provider SDK dependencies are removed. Protocol contracts are tested offline; live availability and model capabilities depend on the configured service. Existing model settings and keyring entries remain compatible.

After the first launch, open **Settings → API**, add a model, and set it as the default to enable AI features across chat and desktop actions.

Web search tools can use DuckDuckGo without an API key. Bing, Tavily, Brave, and Bocha search can be enabled from **Settings → Tools** by selecting a provider and saving its API key in the system keyring.

[TinySearch](https://docs.tinyfish.ai/tinysearch/api/search), TinyFish's web search API for agents, is available as an opt-in engine (**TinyFish**) in **Settings → Tools** with a TinyFish API key. Results default to US/English.

[Firecrawl](https://firecrawl.dev) is also available as an opt-in search engine in **Settings → Tools**. It returns search results with page content as Markdown, and the same Firecrawl API key reaches data providers through [Firecrawl Alexandria](https://alexandria.firecrawl.dev).

<p align="center">
  <img src="assets/screenshots/api.png" alt="API and model settings" width="760">
</p>

> App configuration is stored in `config/app_config.json` and is not committed. It is generated automatically on first launch; see [`config/app_config.example.json`](config/app_config.example.json) for an example.

---

## Shortcuts

| Shortcut | Action |
| --- | --- |
| `Ctrl+Alt+Q` | Open quick ask |
| `Ctrl+Alt+A` | Screenshot + OCR |
| `Ctrl+Alt+N` | Create desktop sticky note |
| `Ctrl+Alt+Space` | Show / hide main window |
| `Ctrl+Alt+E` | Show selection actions when text is selected |

**Settings → Hotkeys** groups shortcuts into Selection, Capture, Notes, Chat, and System, with search, clear binding, and group reset. Built-in actions have default shortcuts; existing custom bindings and cleared bindings are preserved. Custom selection actions can also have their own shortcuts.

Selection shortcuts require a confirmed current text selection. Screenshot operations such as OCR, pinning, copying, and sending to AI work only on a selected region in capture mode; `Ctrl+Alt+A` remains the global entrance. Global shortcuts can be paused and resumed from the tray, and the configured pause/resume shortcut remains available while paused. See the [shortcut guide](docs/zh/shortcuts.md) for details.

---

## Quick Start

> **Windows only for now.** Nemo Assistant relies on Windows-specific libraries
> (`pywin32`, `uiautomation`, global hotkeys), and CI runs on Windows only.
> macOS / Linux are not supported yet.

### Download (recommended)

Grab the latest packaged build from the [Releases](https://github.com/SevenBT/nemo-assistant/releases)
page — no Python setup required. Unzip and run the executable.

### Run from source

Requires Python 3.12+.

```bash
git clone https://github.com/SevenBT/nemo-assistant.git
cd nemo-assistant
pip install ".[desktop]"
python main.py
```

For development:

```bash
pip install -e ".[desktop,dev]"
python main.py
```

For reproducible development with [uv](https://docs.astral.sh/uv/):

```bash
uv sync --extra desktop --extra dev
uv run pytest -q
uv run python main.py
```

On Windows, you can also run:

```bat
run.bat
```

---

## Project Structure

Nemo Assistant groups application code by responsibility. Desktop tools have independent implementations, while the Agent connects through a unified tool protocol.

```text
main.py                  Entry: dependency checks → crash logs → Qt startup
│
├── app/ui/              UI layer, with dedicated controllers for key features
│   ├── main_window          Frameless floating main window (chat / notes)
│   ├── selection_controller Selection capture + action bar
│   ├── screenshot_*         Screenshot overlay / OCR / pinned images
│   ├── sticky_note_*        Desktop sticky notes
│   ├── text_actions         Explain / translate / polish / write back to selection
│   └── components/          Reusable components (message bubbles, Markdown editor, etc.)
│
├── app/agent/           Agent execution, callbacks, hooks, state and checkpoints
├── app/conversation/    Prompts, context budgets, compression and memory consolidation
├── app/llm/             Model gateway, provider protocols, billing and cancellation
├── app/config/          Application configuration, migration and runtime paths
├── app/desktop/         Qt adapters, selection, clipboard, hotkeys and scheduled tasks
├── app/content/         File parsing, OCR and Markdown wiki links
├── app/storage/         Markdown vault, SQLite metadata, JSON sessions and memories
├── app/observability/   Run traces and local diagnostic exports
├── app/tools/           Tool system
│   ├── registry             Registration / discovery / execution / error classification and retry
│   └── *.py                 Built-in tools (search, fetch, files, shell, notes, memory, etc.)
│
└── app/models/          Data models (Message / Session / Note / Memory)
```

### Agent Loop

Each session runs in its own `QThread`, so conversations do not block each other. One turn follows this lifecycle:

```text
prepare → stream → execute → feedback → finalize
prompt     stream     run tools        feed back   persist session
```

Runs can be cancelled at any time, and failures can recover from checkpoints.

### Tool System

Built-in tools inherit from `BuiltinTool`, declare `name / description / parameters / execute`, and are managed by `ToolRegistry`. They are exported in OpenAI Functions format. Tools ship with the app, and their availability can be managed in **Settings → Tools**.

---

## Tech Stack

- **GUI**: PyQt6 + [PyQt-Fluent-Widgets](https://github.com/zhiyiYo/PyQt-Fluent-Widgets)
- **Model access**: httpx shared transport and explicit protocol codecs
- **Storage**: Markdown files (note bodies and attachments), SQLite (note index, stickies, memory) + JSON (sessions, config)
- **OCR**: RapidOCR (ONNX Runtime, local recognition)
- **Scheduling**: APScheduler
- **Other**: keyring (secrets), keyboard (global hotkeys), BeautifulSoup (web parsing)

---

## Packaging

```bat
build.bat
```

The script invokes PyInstaller and uses `Nemo_Assistant.spec` to build the desktop app.
Before publishing a binary release, review [docs/en/release-checklist.md](docs/en/release-checklist.md).

---

## Design Notes

Some implementation trade-offs from building a frameless floating window and cross-app desktop workflows are documented in [`docs/en/development-notes.md`](docs/en/development-notes.md):

- Dragging uses `startSystemMove()`; resizing uses a QApplication event filter + `setGeometry` to avoid ghost borders from `startSystemResize()`.
- Selection capture may inject `Ctrl+C`, which can accidentally trigger SIGINT in terminals, so the outer layer handles `KeyboardInterrupt` and restores the clipboard.
- FluentWindow reapplies internal styles, so QTextEdit foreground color is enforced in `focusInEvent`.
- Embedded-panel confirmation dialogs use native `QMessageBox` instead of qfluentwidgets `MessageBox`, because `MaskDialogBase` expects a top-level window.

---

## Credits

The wiki-link parser, find/replace, and Markdown syntax highlighting in the note editor are ported / adapted from [noteration](https://github.com/lilamr/noteration) (MIT). See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for full third-party license notices.

---

## License

[MIT](LICENSE)

This project uses third-party open-source code. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for copyright and license notices.
