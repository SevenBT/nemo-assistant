# Drawnix Canvas Module Integration Plan

Status: Canvas core features implemented; frozen Windows build acceptance and release hardening remain
Date: 2026-12-19

## 1. Decision

Use Drawnix as the canvas editing foundation for a new, independent Nemo module. Nemo owns the desktop entry point, document library, persistence, AI requests, packaging, and lifecycle. Drawnix supplies the React/Plait canvas UI and editing behavior.

The intended runtime is a locally bundled static frontend hosted inside a desktop WebView. The design does not depend on the Drawnix public website, Electron, or a Next.js server. Nemo's existing model configuration and `LLMGateway` remain the model access path.

The `codex/drawnix-canvas-plan` branch builds on `main` after the Workshop removal. Section 13 records implementation, test evidence, and the remaining release acceptance. The latest static resources have not completed end-to-end acceptance in the frozen Windows executable.

## 2. Goals

- Add a distinct Canvas module for mind maps, flowcharts, freeform diagrams, and whiteboard work.
- Preserve Drawnix's direct-manipulation editing experience, including moving, connecting, styling, and arranging elements.
- Let users reopen and continue editing local documents without relying on browser-profile storage.
- Reuse Nemo's selected model and gateway for explicit diagram generation and targeted canvas edits.
- Keep the feature dormant when it is not open, then measure installation, startup, open-window, and close behavior before release.
- Keep model credentials, filesystem access, and document persistence on the Python side of the WebView boundary.

## 3. Non-goals for the First Release

- Real-time collaboration, accounts, cloud sync, or shared workspaces.
- A general-purpose automation or plugin platform.
- Running Drawnix as a remote hosted page or shipping its Electron application inside Nemo.
- Exposing model keys or arbitrary Python, shell, or filesystem operations to page JavaScript.
- Supporting every upstream Drawnix extension or arbitrary third-party canvas plugin.

## 4. Current Nemo Context

The current desktop application is PyQt6 with qfluentwidgets. The primary window is a compact floating window, defaults to 440 by 700 pixels, and currently has Chat and Notes pages. The Canvas editing surface should not be constrained to that size.

Relevant integration points are:

- `app/ui/main_window.py` owns primary pages, shared services, the `LLMGateway`, and window routing.
- `app/ui/title_bar.py` provides Chat and Notes navigation and the entry to the Canvas library.
- `app/config/runtime_paths.py` defines writable application data paths.
- `app/storage/session_manager.py` demonstrates locked, atomic JSON replacement for local persistence.
- `app/llm/llm_gateway.py` exposes `chat_stream()` and should remain the AI model boundary.
- `Nemo_Assistant.spec` bundles the Drawnix static files and the Qt WebEngine runtime in the Windows executable.

The pinned Drawnix React component exposes element changes, selection, viewport updates, and an `afterInit` board instance. Nemo's adapter uses these callbacks and Plait transforms for controlled edits.

## 5. Product Structure

### 5.1 Module Entry

Add Canvas as a primary module beside Chat and Notes. The Canvas page in the compact primary window is a library and launch surface, not the full editor.

The library should support:

- Creating a blank canvas.
- Showing recent canvases with title, last-edited time, and thumbnail where available.
- Renaming and deleting a document with a clear confirmation for deletion.
- Opening an existing document in the editor.

### 5.2 Editing Window

Open a dedicated, resizable editor window that can maximize. Persist its normal geometry separately from the compact primary window. The first release should prevent the same document from being opened for conflicting edits in multiple windows. Switching documents should save and close the current document before loading the next one.

The editor uses Drawnix's canvas and toolbars. A resizable, collapsible AI conversation panel sits on the right, with the composer anchored at the bottom and conversation history in the same scroll area. Nemo owns the document title, save status, AI conversation, error feedback, and close behavior. Drawnix follows Nemo's language setting.

### 5.3 First-Release Canvas Scope

Keep the Drawnix capabilities that make this an independent canvas module:

- Freeform canvas with text, shapes, connectors, and freehand marks.
- Flowchart and mind-map creation and editing.
- Markdown outline to mind-map and Mermaid description to editable flowchart where supported by the pinned upstream packages.
- Image insertion, subject to local asset persistence and size limits.
- Undo and redo, zoom, selection, import/export of Drawnix documents, and export to PNG.

Avoid adding collaboration or a second editor surface in the first release. Confirm the exact upstream features and keyboard behavior against the chosen commit before freezing scope.

## 6. Runtime Architecture

### 6.1 Component Responsibilities

- **Canvas library page:** lists documents and launches the editor.
- **Canvas editor window:** owns the canvas host, document session, save lifecycle, and AI interaction.
- **Canvas AI conversation:** owns the bottom composer, hidden-by-default conversation history, target clarification, and AI response status.
- **WebView host adapter:** loads the locally packaged Drawnix frontend and applies host restrictions.
- **Canvas bridge:** exchanges versioned, bounded messages between the PyQt host and frontend.
- **Canvas document store:** validates and atomically persists native Nemo documents and associated media.
- **Canvas AI service:** runs model requests through the shared `LLMGateway` on a worker thread and returns validated operations.

The frontend must be built in a separate, pinned Drawnix checkout or vendored source snapshot. A release build bundles only the required static output and runtime assets. Node and the Drawnix development server are development/build prerequisites only, not desktop runtime dependencies.

### 6.2 WebView Host Decision

Nemo currently has no embedded web runtime. Stage 0 compared the available Windows approaches with isolated Drawnix hosts. The selected host is PyQt6 Qt WebEngine. Its official Qt widget binding loaded the pinned Drawnix build and mounted the canvas, with one loaded-canvas sample at 133.6 MiB private working set. The WebView2 comparison mounted the canvas through a third-party `qtwebview2` `0.6.0rc10` host, with one sample at 204.3 MiB private working set. These are host prototypes, not Nemo integration measurements or release budgets.

WebView2 remains a viable alternative because an installed Evergreen runtime can reduce the runtime shipped with Nemo. Its current Qt embedding path has higher integration risk. `qtwebview2` `0.6.0rc10` is still a release candidate, its PyPI `0.5.0` package uses a different legacy backend, and the tested `file://` origin loaded the page shell without mounting the Drawnix canvas. The working test required a loopback HTTP origin. Qt WebEngine has a larger runtime distribution footprint, so its package delta still needs measurement.

The selected and integrated host is PyQt6 Qt WebEngine. The pinned Drawnix build requires an HTTP-like local origin to mount its canvas, so each editor starts a static file server bound only to `127.0.0.1` on an ephemeral port. The server reads only from the bundled resource directory and stops when the editor closes. WebEngine request interception permits only that window's origin and Qt's QWebChannel script. Page navigation is also restricted to that origin. Drawnix requires no Next.js, Electron, or runtime Node service.

Release acceptance requires functional verification of clipboard behavior, close handling, and clean shutdown. Runtime memory measurements are outside the acceptance criteria.

### 6.3 Static Asset and Origin Policy

- Load only the bundled, pinned Drawnix build.
- Do not navigate the editor WebView to arbitrary external URLs.
- Keep a strict Content Security Policy and restrict bridge messages to the expected local origin/frame.
- Treat imported diagrams, image metadata, text, and URLs in canvas documents as untrusted input.
- Do not rely on WebView local storage as the source of truth for documents.

## 7. Canvas Bridge and Document Operations

The bridge is an application contract, not a general scripting API. Give every message a protocol version, request ID, bounded payload, and explicit success/error response.

Initial frontend-to-host events:

- Editor ready and document load acknowledgement.
- Document value, selection, and viewport changes.
- User requests to save, export, or invoke an AI action.
- AI prompt submissions with the IDs of the currently selected elements.
- Editor errors and unsaved-change state.

Initial host-to-frontend operations:

- Load a validated document and its local media references.
- Apply a validated, allowlisted canvas operation.
- Update application theme/language where supported.
- Report save status and host-side errors.
- Stream AI progress/replies and apply accepted AI operations to the canvas.

Canvas operations should address elements by document-local ID. Supported operation families for AI and host actions should be explicit:

- Create supported text, geometry, connector, and mind-map elements.
- Update text and supported style fields such as fill, stroke, and opacity.
- Move an element by a bounded offset or set a bounded position.
- Delete explicitly targeted elements at the user's request.
- Apply an operation batch as one undoable transaction.

Alignment and distribution are provided by Drawnix's native toolbar and remain toolbar actions. They are not part of the AI operation protocol.

AI may delete selected or otherwise explicitly identified elements directly. Each complete AI response, including deletion, must be recoverable with one undo action.

All updates should use Plait operations/transforms so the canvas history remains coherent. Direct DOM mutation or bypassing the editor's operation/history model is not acceptable.

## 8. AI Behavior

### 8.1 Model Routing

Use the same default model and provider configuration as Nemo Chat. The WebView must never receive API keys. The Python host sends requests through `LLMGateway.chat_stream()` from a cancellable worker and relays progress/results to the editor.

AI is user-triggered. The editor should show which content will be sent, allow cancellation, and make it clear that remote providers may receive the selected prompt and canvas context. Drawing, saving, and exporting should continue to work when AI is unconfigured or offline.

### 8.2 Context Scope

AI context includes the current prompt, recent canvas conversation, full canvas state, and selection as a focus hint. If the revision is unchanged, the request carries a short unchanged marker. When the canvas changes, the current state is sent. Large canvases can be read by ID or through revision-bound pages. Embedded image data stays local.

### 8.3 Generate and Edit Flow

- **Generate and refine:** create mind maps from Markdown outlines and flowcharts from Mermaid. The model reads the converted diagram and applies one refinement batch.
- **Targeted edit and layout:** edit nodes and connectors by ID. Local edits go directly through model tools. The whole-canvas layout button runs ELK before AI refinement. Drawnix native tools handle alignment and distribution.
- **Apply and recover:** valid operations apply directly. AI batches and a complete user request share one undo step. Manual edits retain multi-step undo and redo. Invalid, cancelled, or failed operations leave the document unchanged.
- **Conversation persistence:** save conversation and tool calls per canvas. Show history and prompt in the right-side panel and restore them when the document is reopened.

The model response is untrusted. Validate schema, operation count, element IDs, supported element types, text length, colors, opacity, coordinate bounds, and media references before applying anything. Unknown IDs, duplicate IDs, unsupported fields, and malformed geometry fail closed with an actionable error.

## 9. Local Document Storage

Use an app-owned directory beneath `data/`, separate from notes and sessions. Each document should have a stable ID and a versioned schema containing:

- Document ID, title, schema version, and created/updated timestamps.
- Drawnix/Plait element data required to restore editable content.
- The canvas's AI conversation history, so the user can continue it after reopening the document.
- Viewport and supported document presentation preferences.
- The current Drawnix format embeds images as validated Base64 data URLs in canvas elements. No user-provided local filesystem paths are stored.

Write documents atomically using a same-directory temporary file and replacement, following the session store's crash-resistance pattern. Debounce ordinary canvas changes, flush pending changes on close, and report save failures without silently discarding the last valid file. Keep an in-memory dirty state until the write succeeds.

The current implementation uses Drawnix embedded images and stores no user-provided local filesystem paths. A future move to separate media files would need a controlled document-scoped directory and migration path.

The native Nemo document is the source of truth and stores the per-canvas AI conversation. The first release must import and export Drawnix documents for interoperability with the pinned upstream format. Interchange carries supported canvas content and media, while Nemo-specific AI conversation history remains in the native Nemo document. Validate round trips against the pinned upstream version. PNG export is also supported.

## 10. Resource and Lightweightness Policy

- Do not initialize the WebView or load Drawnix during Nemo startup.
- Opening Canvas library should not create a browser process.
- Create the WebView only when a document editor opens.
- On editor close, save and destroy page/host references and verify the app-owned browser process resources are released or returned to an agreed baseline.
- Avoid loading a second copy of the frontend for each document window in the first release.
- Defer thumbnail generation and nonessential media work until needed.

The current Drawnix importer rejects files larger than 32 MiB as an initial file-size guard. Drawnix embeds local images as Base64 data URLs inside elements, so image-heavy documents grow quickly. Revisit the import cap and image limits by checking support for representative files and handling invalid or oversized documents cleanly.

Before release, verify functional behavior in the packaged app with a blank canvas, a representative document and an image-heavy document. Confirm import errors are shown clearly, saved documents reopen, exports are usable, and the editor closes cleanly. Runtime memory measurements are not planned.

## 11. Packaging and Upstream Maintenance

- Pin Drawnix and Plait source revisions and frontend dependency lock state.
- Build static assets in a reproducible frontend build step. Do not download packages during desktop startup or release execution.
- Add only required static outputs to PyInstaller data; verify one-file extraction paths and asset lookup under `sys._MEIPASS`.
- Keep the Python application runtime free of Node/Electron unless a future architecture review explicitly changes that decision.
- Record upstream Drawnix, Plait, Slate, and bundled asset licenses in third-party notices. Audit all included icon/font/image assets and preserve required notices.
- Define a process for reviewing upstream security fixes and testing upgrades against the bridge protocol and saved document schema.

## 12. Verification Plan

### Host and Packaging Spike

- Load the production Drawnix static build from a packaged local path with networking disabled.
- Verify clean startup, font/asset loading, high-DPI behavior, keyboard shortcuts, clipboard copy/paste, window close, and WebView cleanup.
- Verify package startup and feature behavior against the established Nemo baseline.
- Confirm a failed/missing WebView runtime gives a clear recoverable message and does not break Chat or Notes.

### Document Lifecycle

- Create, rename, save, close, reopen, and delete a canvas.
- Verify autosave, atomic replacement, crash interruption recovery, asset persistence, and migration from supported document schema versions.
- Verify multiple-document switching cannot overwrite unsaved content or create conflicting writers.

### Canvas and Bridge

- Exercise representative freeform, flowchart, and mind-map documents.
- Verify stable IDs, AI position/style changes, native toolbar alignment/distribution, connectors, selection, and undo/redo.
- Verify selected-element context by default, clarification among new diagram/whole canvas/specific elements when there is no selection, direct application of valid edits and deletions, one-step undo, and hidden-by-default conversation history that persists per canvas.
- Verify import/export round trips with Drawnix documents from the pinned upstream version, including supported media. Confirm that Nemo-specific AI history stays with the native Nemo document.
- Reject oversized, malformed, wrong-origin, unknown-version, unknown-ID, and unsupported bridge messages.
- Verify imported paths and media cannot escape the managed asset directory.

### AI

- Use mocked gateway responses to test generation, targeted updates and deletion, clarification, apply, cancel, validation failures, undo grouping, and provider errors.
- Verify keys never enter WebView messages or frontend storage.
- Keep real-provider quality/availability checks separate from offline automation. This plan does not imply live model validation.

### Regression and Release

- Run the repository checks applicable to PyQt UI, storage, bridge, and PyInstaller packaging.
- Verify Chat, Notes, selection actions, screenshot flows, and shutdown behavior with Canvas unused and after Canvas closes.
- Include a Windows packaged-artifact smoke test because the target host and release bundle are platform-specific.

## 13. Delivery Phases and Gates

### Phase 0: Host Feasibility and Package Size

Compare Qt WebEngine and WebView2 hosting options. The selected PyQt6 Qt WebEngine host loaded the pinned local Drawnix build. A previous locked PyInstaller build measured the no-Canvas baseline at 137.93 MiB and the Canvas build at 293.11 MiB. These are package-size figures from an earlier bundle snapshot. Runtime memory measurement is excluded from the feature acceptance plan. Work continues against functional behavior and bug fixes.

### Phase 1: Local Canvas Library and Manual Editing

**Progress:** the title-bar Canvas entry, local document library, resizable Qt WebEngine editor, native document persistence, language following, local request filtering, Drawnix import/export, and PNG export are implemented. The current adapter bundle contains 55 files totaling 6,156,804 bytes. Qt WebEngine tests cover QWebChannel, document creation, persistence, reopen, thumbnails, and host cleanup. Parsing and export behavior have automated coverage. The library displays saved static thumbnails without starting the Canvas engine.

**Remaining acceptance:** rebuild the frozen Windows EXE with the current adapter resources, then verify library/editor startup, editing, save/reopen, Drawnix import/export, PNG export, clipboard, and clean shutdown. Full acceptance of the latest resource version is not confirmed.

### Phase 2: AI Generation

The Canvas editor uses a resizable, collapsible right-side conversation panel. Each document saves its conversation and tool calls. Canvas editing uses Nemo's AgentLoop and a dedicated `CanvasToolRuntime` with native tool calls. Regular chat can load the Canvas creation tool but cannot read or edit existing canvases.

`create_diagram` creates or replaces a mind map or flowchart, `get_canvas_state` reads IDs or revision-bound pages, and `edit_canvas` changes nodes and edges by ID. The model refines new diagrams after conversion. A dedicated whole-canvas button runs ELK before AI refinement. Revision checks, failure feedback, multi-step undo/redo, static previews, and cancellation are implemented. Manual alignment and distribution remain in Drawnix's native toolbar.

Qt WebEngine tests cover mind maps, Mermaid flowcharts, node and edge edits, refinement, undo/redo, save/reopen, and a 99-operation cascading-delete batch. DeepSeek has passed a basic live check for chat creation, adding 12 JDK version nodes, undo/redo, and save/reopen. This does not establish broad model quality, provider reliability, or failure recovery.

### Phase 3: Targeted AI Editing and Hardening

Core connector edits, node sizing and styling, transaction rollback, cancellation, revision conflict handling, and document validation are implemented with automated coverage. Frozen Windows acceptance, package and license review, representative large-canvas performance, broader live-model failure recovery, and document migration validation remain.

Frozen Windows functional acceptance remains a release gate.

## 14. Implementation Validation Items

The selected Qt WebEngine host has these remaining release validation items:

- Rebuild the frozen Windows executable with the current 55-file adapter bundle, then verify Canvas startup/editing, save/reopen, clipboard, close, and shutdown.
- Verify Drawnix import/export round-trip using a file produced by the pinned upstream build, plus PNG export.
- Check Qt WebEngine worker loading/cancellation, image/document size limits, error recovery, and old-document migration.
- Review current package size and third-party licenses, and measure layout time/UI responsiveness on representative large canvases.
- Record the basic DeepSeek smoke test separately from broader provider quality and reliability checks.

## 15. References

- Current Nemo page/navigation composition: `app/ui/main_window.py`, `app/ui/title_bar.py`.
- Nemo shared model gateway: `app/llm/llm_gateway.py`.
- Nemo runtime data directories: `app/config/runtime_paths.py`.
- Atomic local session persistence pattern: `app/storage/session_manager.py`.
- PyInstaller data and Qt collection: `Nemo_Assistant.spec`, `build.bat`.
- Drawnix source and build scripts: [plait-board/drawnix](https://github.com/plait-board/drawnix).
- Drawnix canvas component callbacks: [`drawnix.tsx`](https://github.com/plait-board/drawnix/blob/develop/packages/drawnix/src/drawnix.tsx).
- Plait geometry and style fields: [`geometry.ts`](https://github.com/worktile/plait/blob/develop/packages/draw/src/interfaces/geometry.ts).
- Plait alignment transforms: [`align.ts`](https://github.com/worktile/plait/blob/develop/packages/common/src/transforms/align.ts).
- Plait property transforms: [`property.ts`](https://github.com/worktile/plait/blob/develop/packages/common/src/transforms/property.ts).
