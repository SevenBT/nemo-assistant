# Changelog

All notable changes to this project will be documented in this file.

This project follows a lightweight changelog format inspired by Keep a Changelog, and uses semantic versioning once stable releases begin.

## [Unreleased]

### Fixed

- Fixed narrow-window clipping and overflow across the desktop UI: settings navigation selection rows, long list/card titles, chat bubbles and windowed history, attachment cards and pending-attachment strips, trace records, question anchors, sticky note titles, and toast notifications now fit their containers with pixel-width elision and tooltips where a single line cannot grow.

## [0.3.0] - 2026-11-15

### Added

- Custom selection actions with editable prompts, icons, ordering, and rewrite previews.
- A local file picker beside the chat input for adding attachments.
- Screenshot annotations, capture actions, and an active screenshot pin highlight.
- Rich-text desktop stickies with images, local reminders, per-note appearance, templates, and TXT/PNG export.
- Categorized, searchable shortcut settings with scoped selection/capture actions, custom-action bindings, and tray pause/resume controls.
- A generated-tool build and review workflow with validation before installation.
- Redacted diagnostic export with an editable preview for reviewing Agent runs.
- An independent evaluation CLI with offline production Agent scenarios and opt-in real-model evaluation and judging.

### Changed

- Replaced LiteLLM and provider SDKs with shared httpx transport and explicit Chat Completions, Responses, Claude Messages, and Cohere Chat v2 protocols, preserving existing model settings and keyring entries.
- Separated Agent execution, request preparation, desktop integration, and evaluation boundaries.
- Replaced the local tiktoken tokenizer with a lightweight conservative token-budget estimator and bounded, session-scoped calibration from provider-confirmed input usage; bounded conversation compression and append-only prompt cache prefixes remain unchanged.
- Updated run records to retain provider-reported usage and charges when available; removed local price estimates and user-maintained price tables.
- Simplified sticky-note editing: legacy checklists become ordinary paragraphs while retaining text, other rich formatting, and images. Checkbox state is no longer retained.
- Moved evaluation out of desktop settings into the standalone evaluation package.

### Fixed

- Improved selection popup timing, sizing, and capture reliability.
- Stabilized screenshot capture and shortcut restoration after leaving capture mode.
- Brought selection and screenshot follow-up actions into the chat view.
- Improved theme contrast, font rendering at fractional display scales, and sticky-editor focus after window activation.
- Hardened Agent cancellation and settlement, malformed tool-call handling, disabled-tool execution, and conflicting user-tool names.
- Rejected empty conversation summaries and enforced compression budgets.
- Included local OCR models, configuration, and UI Automation DLLs in the Windows executable.

## [0.2.0] - 2026-07-19

### Changed

- Improved chat interaction reliability and safety.
- Optimized chat rendering updates.
- Added automated Windows Draft Release packaging.
- Added release metadata and version consistency validation.

### Fixed

- Fixed issues affecting chat interaction behavior.

## [0.1.0] - 2026-07-04

First public release: floating desktop AI assistant with selection actions,
screenshot OCR, Markdown notes and stickies, a tool-calling agent, and
observable agent runs. Windows only.

### Added

- Security policy for responsible vulnerability reporting.
- Public development notes for frameless window, selection capture, theme, and dialog implementation trade-offs.
- Dependency license notes for source and binary release preparation.
- Dependabot configuration for Python dependencies and GitHub Actions.
- uv lock workflow for reproducible development and CI installs.
- Release checklist covering source, Windows binary, and dependency license review.
- Repository consistency checks for metadata, Markdown links, stale placeholders, and PyInstaller hidden imports.

### Changed

- Aligned public documentation with the `SevenBT/nemo-assistant` repository URL.
- Renamed the PyInstaller spec and packaged executable branding to Nemo Assistant.
- Replaced placeholder-style default model templates with conservative starter examples.
- Documented web search provider configuration.

### Fixed

- Corrected the show/hide shortcut in English and Chinese README files.
- Added the missing `pytest-cov` development dependency used by the contribution guide.
- Replaced references to an untracked screenshot AI TODO document with public documentation.
