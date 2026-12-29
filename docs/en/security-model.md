# Security Model

> [中文](../zh/security-model.md)

Nemo Assistant is local-first, but it can still perform powerful actions on the user's machine. This document describes the intended safety boundaries for contributors and maintainers.

## Trust Boundaries

- Markdown notes and their attachments live in the user's selected local vault, defaulting to `data/notes/vault/` in a source checkout. In a frozen Windows build, config, databases, sessions, traces, screenshots, logs, and other mutable state live under `%LOCALAPPDATA%\\Nemo Assistant`, while bundled assets remain read-only resources beside or inside the executable.
- Provider API keys and search API keys are stored through the operating system keyring.
- Built-in tools run inside the local desktop app process unless the tool explicitly creates a subprocess.
- The application loads only built-in tools shipped with it and does not load user-defined scripts.

## Removed User-Defined Tool Support

Nemo no longer supports user-defined script tools or AI-generated tools. The application has removed their loading, execution, build, review, installation, editing, and testing code. The former security design is retained in [`workshop-advanced-generation-design`](../design/workshop-advanced-generation-design.md) as historical documentation and does not describe current capabilities.

## Policy Metadata

This policy applies to the current built-in tool execution path.

| Policy ID | Value |
| --- | --- |
| disabled_tool_execution_gate | true |

## Dangerous Capabilities

The following tool classes need extra care:

- File reads and writes.
- Shell command execution.
- Python code execution.
- Clipboard read/write.
- Web fetching and search.
- Scheduled tasks and reminders.
- Note and memory mutation.

Users can enable tools as needed in **Settings → Tools**.

The `exec` tool uses Restricted mode by default. Restricted mode allows a small set of read-only commands, blocks interpreters and test runners, rejects PowerShell and shell operators, rejects Git mutation and external-preprocessor options, resolves binaries outside the workspace, sanitizes child environment variables, and validates path arguments against the configured workspace. Local mode preserves full shell execution and asks for confirmation by default. Users can disable that confirmation in Settings → Tools. Local mode grants the current user's process permissions and does not provide a workspace sandbox.

## Current Defaults

Search providers that require API keys store those keys in keyring; if a configured key is missing, web search falls back to DuckDuckGo. When Keenable is selected, search queries are sent to Keenable and are logged under its default data policy, with or without a key; only an Enterprise zero-data-retention agreement differs (https://docs.keenable.ai/data-privacy). When SearchApi is selected, search queries are sent to SearchApi, and past searches stay available in the account's search history (https://www.searchapi.io/docs/search-history-api).

## Contributor Checklist

When adding or changing tools:

- Validate file paths through shared helpers instead of manual string checks.
- Keep network requests bounded by explicit timeouts.
- Redact keys, tokens, passwords, and authorization headers from traces and logs.
- Avoid passing the full parent process environment into subprocess tools.
- Prefer read-only tools where possible; mark mutation clearly in tool descriptions.
- Add tests for path traversal, SSRF, command execution, and secret redaction when relevant.

## Release Checklist

Follow the [release checklist](release-checklist.md) before shipping a binary.
