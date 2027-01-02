# Development Notes

> [中文](../zh/development-notes.md)

These notes capture implementation trade-offs that are useful for contributors. They intentionally avoid local assistant rules or maintainer-only workflow preferences.

## Frameless Window

- Window dragging uses `startSystemMove()` instead of Python-calculated offsets.
- Resizing uses a QApplication-level event filter plus `setGeometry()` to avoid ghost borders from `startSystemResize()`.
- Empty edge values should use `Qt.Edge(0)`.
- `QSizeGrip` is not used because it does not work reliably in this frameless setup.
- On Windows 11, the main window requests DWM rounding in restored mode and square corners when maximized. Keep this preference in sync with the application's custom maximized state.
- The main title bar is a single row shared with the window controls. The left sidebar toggle sits at the far left, while Chat, Notes and Canvas stay centered as text modules. Sticky notes and screenshot form a right-aligned capsule fixed immediately left of the assistant and settings tool group. The settings entry uses the standard Fluent gear glyph and sits immediately left of the window caption controls. The tool group reserves its width across views, so the capsule stays fixed when an assistant toggle changes visibility. The active module uses a filled neutral state and inactive modules do not draw a focus outline. Each view keeps its search field inside its own left list panel.

## Selection Capture

- Selection capture prefers UI Automation and falls back to a temporary clipboard copy.
- The clipboard fallback injects `Ctrl+C`, then restores the previous clipboard content.
- During development, global `Ctrl+C` can accidentally reach the launching terminal, so the capture layer handles `KeyboardInterrupt` and keeps the app alive.

## Lightweight Model Transport

- All providers use one httpx transport; LiteLLM, the OpenAI SDK and SDK background warmup are removed. There are no model probe requests at startup. DNS/TLS and server latency can still affect a first request.
- Explicit codecs handle Chat Completions, Responses, Claude Messages and Cohere Chat v2. Provider identity selects the default; a model entry can override api_protocol. Custom unknown providers require api_base. Azure uses its resource /openai/v1 endpoint and deployment name.
- Existing LiteLLM-named config fields and keyring slots are storage aliases only. They do not select a second runtime. The model editor preserves extra fields and offers a protocol selector.
- Pools are owned by gateways and closed explicitly. One background asyncio loop per pool allows cancellation while waiting for headers, receiving keepalives or reading data, without closing other requests. Phase timeouts and optional total deadlines are separate.
- Validate terminal events and every complete tool call before exposing executable calls. Broken JSON, conflicting IDs/signatures, duplicate IDs, truncated tools and missing terminal events fail closed. Once text, reasoning or tool fragments arrive, the gateway does not retry the request or switch protocols.
- Preserve Gemini tool signatures, Claude signed content blocks and Responses reasoning/output items through Agent iterations and persisted Message history. Image content and tool results survive translation; unsupported content raises an error rather than disappearing.
- Usage remains unknown when absent; partial fields do not imply zero. No local pricing lookup is performed. Errors are sanitized before UI/log persistence. Logs include provider/model/protocol/profile revision, without prompts or keys.
- Offline wire contracts, SDK-forbidden subprocesses, loopback cancellation tests and independent evaluation cover this implementation. These are not live certification for every supplier/model. See [the implementation design](../design/shared-lightweight-provider-design.md).

## Agent Execution

- `Agent` owns one run: `start()` and `run_sync()` share an atomic single-use guard. Construct a fresh Agent and context for the next run. `is_running` includes synchronous execution and settlement. `wait()` returns after settlement; the execution thread must read `result` instead of waiting for itself.
- `AgentLoop` owns the synchronous state machine and read-only tool pool. Qt's `AgentThread` calls `Agent.run_sync()` on its QThread. The facade publishes a result snapshot, finalizes Trace, sends one complete `on_done` snapshot and releases waiters even if a callback fails.
- `result.messages` preserves the input prefix and includes the final assistant response with provider metadata. Consumers must not append `answer` again. Cancelled or failed tool groups can remain partial evidence; they are not replayable completed groups.
- `RequestPreparer` runs before every normal and wrap-up request; wrap-up always disables tools. Legacy `before_turn` runs once and changes only the initial request view. The desktop factory creates a fresh `ConsolidatingRequestPreparer` for each run, preserving authoritative history and deduplicating summary/archive writes by source fingerprint.
- Compression retains system/developer instructions, the latest user input and the latest complete tool group. Surviving messages keep opaque provider fields and image content. The shared budget includes tool schemas and serialized provider fields; image token costs remain provider-specific estimates. Mandatory context that cannot fit the compression budget fails explicitly. Summary cancellation closes the stream and prevents subsequent archive/model work.
- Immutable `ExecutionPolicy` controls turn, worker and failure limits; defaults remain 10 turns, 4 workers and 5 failures. Writes remain serial barriers; registry execution gates and retries remain in the tool adapter. See [the refactor design](../design/agent-loop-refactor.md).

## Theming

- Classic White is the default when there is no saved theme. Its white content area and light gray sidebar use neutral colors, including for status indicators.
- Application fonts share an explicit fallback chain with Fluent widgets. On Windows, outline antialiasing and disabled hinting keep fine diagonal strokes legible at fractional scales. Rich-text views can use the Segoe UI Variable Text weight axis for regular Latin glyphs. Preserve explicit font choices and user-selected sizes.
- FluentWindow may reapply internal styles after widgets are constructed.
- QTextEdit foreground colors sometimes need reinforcement when focus changes.
- QPlainTextEdit does not support `setTextColor`; use its Text palette and syntax highlighter. Changing character formats on focus can emit `textChanged` and incorrectly update note timestamps.
- Theme-aware highlights should use translucent overlays rather than one fixed color.
- Pair foreground and background colors for normal, hover, pressed and disabled states. Use `theme_text_color` for colored text and `contrasting_text` for filled buttons; an accent suitable for decoration may be unreadable as text.
- Screenshot capture chrome and its AI menu share a fixed dark palette. OCR follows the application theme. Native menus use `menu_stylesheet`, and native status labels use `set_text_role` to follow later theme changes.

## Embedded Dialogs

Embedded settings pages use the themed Qt message box in `app.ui.message_boxes` for confirmations. qfluentwidgets `MessageBox` expects a top-level parent and can block interactions when used inside stacked panels. Confirmation buttons name the action and default to Cancel.

## Startup

The main shell preloads the WebEngine-backed Markdown editor before it becomes interactive, while OCR remains deferred. The note editor stays resident so the Notes page can present its rendered document immediately. OCR starts in a private worker process when OCR or image text extraction is first requested. With no saved main-window size, the window starts maximized to the screen's available area; saved size and maximize state are restored. The Canvas library stays in the main window, and opening a document loads its WebEngine editor into that page on demand. A Canvas editor starts its ten-second cleanup timer only after the user returns to the Canvas library.

## Memory and On-Demand Loading

- Chat history builds the newest 80 messages first in small batches, prepends older pages of 40 near the top and trims old bubbles outside the live window. The anchor rail maps message entry indices to bubble positions; clicking an unloaded anchor loads its range. Switching sessions cancels pending batches and releases old bubbles with deferred deletion.
- Session list rows use non-persisted summaries. Full sessions load from JSON on demand with per-ID coalescing; sessions with active turns, edits, pending saves or failed saves stay pinned in memory. Cached objects are removed only after an atomic save succeeds.
- Context budgeting uses a lightweight conservative estimator with no local tokenizer package or background loading. Provider-confirmed input usage from the previous successful request calibrates append-only requests in the same session; missing usage, history reordering, model/tool changes or compression fall back to a full estimate. Confirmed usage stays in bounded memory without copying message bodies and is cleared when the session is deleted; local estimates never replace provider usage in traces or billing.
- Canvas editors schedule one 10-second shutdown timer per document only after returning to the library preview. Reopening cancels the countdown; flush or close failures keep the editor pending and retry without force closing. Editors stay alive while another module is active.
- Image previews and attachment thumbnails use `QImageReader` scaled reads sized from the display box, widget device pixel ratio, EXIF orientation and aspect ratio, falling back to a full read for unsupported formats. No image cache is kept.

## Drag Reordering

When two Qt list widgets behave differently, compare their event overrides before adding more painting or drag logic. Prefer native `InternalMove` and persist the result from model row movement when possible.

## Screenshot AI

Screenshot OCR and screenshot-to-model vision are separate paths:

- OCR is local and extracts text from pixels.
- Vision sends image content to the selected model, if the model is configured as vision-capable.

See [screenshot-ai.md](screenshot-ai.md) for the dedicated screenshot AI flow.
