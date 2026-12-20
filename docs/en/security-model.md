# Security Model

> [中文](../zh/security-model.md)

Nemo Assistant is local-first, but it can still perform powerful actions on the user's machine. This document describes the intended safety boundaries for contributors and maintainers.

## Trust Boundaries

- User notes, memories, sessions, traces, screenshots, and config live under local `data/` and `config/` directories.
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

High-risk tools should stay disabled by default in example configs. Users can enable them as needed in **Settings → Tools**.

## Current Defaults

`config/app_config.example.json` disables the highest-risk tool states by default:

- `exec`
- `run_python`
- `save_file`

Search providers that require API keys store those keys in keyring; if a configured key is missing, web search falls back to DuckDuckGo. When Keenable is selected, search queries are sent to Keenable and are logged under its default data policy, with or without a key; only an Enterprise zero-data-retention agreement differs (https://docs.keenable.ai/data-privacy). WebRouter needs no key: it is built with `use_environment=False`, so it never reads provider API keys from the environment, and queries go to the keyless providers it tries, under each provider's terms.

## Contributor Checklist

When adding or changing tools:

- Validate file paths through shared helpers instead of manual string checks.
- Keep network requests bounded by explicit timeouts.
- Redact keys, tokens, passwords, and authorization headers from traces and logs.
- Avoid passing the full parent process environment into subprocess tools.
- Prefer read-only tools where possible; mark mutation clearly in tool descriptions.
- Add tests for path traversal, SSRF, command execution, and secret redaction when relevant.

## Release Checklist

Before shipping a binary release:

- Run the test suite.
- Run `python scripts/check_repo.py`.
- Run a PyInstaller build from a clean `dist/` directory.
- Review bundled dependency licenses.
- Check that packaged builds do not contain local `config/`, `data/`, logs, caches, or API keys.
