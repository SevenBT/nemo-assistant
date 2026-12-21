# Contributing Guide

Thanks for your interest in Nemo Assistant! This document explains how to set up
the development environment, run tests, and submit changes.

> This project is primarily developed and run on **Windows**. Some capabilities
> (global hotkeys, selection capture, screenshots) depend on Windows-only
> libraries (`keyboard`, `uiautomation`, `pywin32`). On other platforms the core
> logic and tests can run, but desktop interaction features are not guaranteed to
> work.

## Development Environment

Install a Python version supported by [pyproject.toml](pyproject.toml) and
synchronize the locked desktop dependencies from the repository root.

```powershell
uv sync --extra desktop --extra dev --frozen
uv run --no-sync python main.py
```

After the first launch, open **Settings → API** to add a model and set it as the
default. API keys are stored securely through the system keyring and are never
written to plaintext config.

## Running Tests

Run the repository checks for documentation changes. For code changes, run the
checks and tests relevant to the affected behavior. Use the offscreen Qt
platform on headless runners.

```powershell
$env:QT_QPA_PLATFORM = "offscreen"
uv run --extra desktop --extra dev --frozen python scripts/check_repo.py
uv run --extra desktop --extra dev --frozen pytest -q
```

For the independent evaluator, see its [development workflow](evals/README.md#evaluator-development-and-compatibility).

Check coverage:

```bash
pytest --cov=app --cov-report=term-missing
```

Make sure all tests pass before opening a PR. When adding a feature or fixing a
bug, please add corresponding tests.

## Code Style

- Follow **PEP 8**, and add type annotations to function signatures where
  practical.
- Prefer small, focused files and functions (aim for <800 lines per file, <50
  lines per function).
- Handle errors explicitly; do not silently swallow exceptions.
- Never hard-code secrets. Secrets always go through the keyring or environment
  variables.
- Implementation conventions for PyQt6 frameless windows are documented in
  [docs/en/development-notes.md](docs/en/development-notes.md), which records the
  pitfalls and correct approaches for dragging, resizing, theming, FluentWindow,
  and more. Reading it before changing UI is recommended.

## Commits & PRs

- Commit messages are in **English** and follow the
  [Conventional Commits](https://www.conventionalcommits.org/) format:
  `feat: ...` / `fix: ...` / `refactor: ...` / `docs: ...` / `test: ...` / `chore: ...`
- Keep each commit and PR focused on one change. In the PR, describe what changed,
  why, and how you verified it.
- Stay on the current working branch unless the task calls for a different
  branch. When starting on `main` or `master`, create a working branch from the
  latest available `main` before editing. Make and commit task changes on the
  working branch and submit them through a pull request. See [AGENTS.md](AGENTS.md)
  for agent branch naming and recovery steps.

## Reporting Issues

When filing an issue, please include: your OS version, Python version,
reproduction steps, and the error stack from `crash.log` (if any).
