from app.agent.contracts import ToolExecutionContext
from app.runtime.cancellation import CancellationToken
from app.storage.db_manager import DatabaseManager
from app.storage.note_manager import NoteManager
from app.ui.note_agent_runtime import NoteAgentRuntime


def _context(cancel_token=None):
    return ToolExecutionContext(
        session_id="note:7",
        trace_id="trace",
        call_id="call",
        cancel_token=cancel_token or CancellationToken(),
    )


def _snapshot(note_id=7, revision=3, content="# Current\n\nUnsaved body"):
    return {"id": note_id, "title": "Current", "revision": revision, "content": content}


def test_runtime_exposes_only_scoped_note_tools(notes):
    runtime = NoteAgentRuntime(notes, lambda: _snapshot(), lambda _revision, _content: True)

    definitions = runtime.definitions()

    assert [item["function"]["name"] for item in definitions] == [
        "read_current_note", "search_notes", "replace_current_note", "create_note",
    ]
    assert runtime.describe("read_current_note").read_only
    assert runtime.describe("search_notes").read_only
    assert not runtime.describe("replace_current_note").read_only
    assert runtime.describe("delete_note") is None
    assert all(item["function"]["parameters"]["additionalProperties"] is False for item in definitions)


def test_read_current_note_returns_unsaved_editor_snapshot(notes):
    runtime = NoteAgentRuntime(notes, lambda: _snapshot(), lambda _revision, _content: True)

    result = runtime.execute("read_current_note", {}, _context())

    assert result == {
        "status": "success",
        "data": {"id": 7, "title": "Current", "revision": 3, "content": "# Current\n\nUnsaved body"},
    }
    assert "\"status\":\"success\"" in runtime.format_result(result)


def test_read_current_note_fails_without_current_markdown(notes):
    runtime = NoteAgentRuntime(notes, lambda: None, lambda _revision, _content: True)

    result = runtime.execute("read_current_note", {}, _context())

    assert result["status"] == "error"
    assert "Select a Markdown note" in result["data"]["message"]


def test_search_notes_returns_bounded_preview_without_vault_paths(notes):
    note = notes.create("Searchable title", "A distinctive keyword in the body")
    runtime = NoteAgentRuntime(notes, lambda: _snapshot(), lambda _revision, _content: True)

    result = runtime.execute("search_notes", {"query": "distinctive keyword"}, _context())

    assert result["status"] == "success"
    assert result["data"]["notes"] == [{
        "id": note.id,
        "title": "Searchable title",
        "preview": "A distinctive keyword in the body",
    }]
    assert str(notes.vault_dir) not in runtime.format_result(result)


def test_search_notes_rejects_unknown_arguments_and_long_queries(notes):
    runtime = NoteAgentRuntime(notes, lambda: _snapshot(), lambda _revision, _content: True)

    extra = runtime.execute("search_notes", {"query": "x", "path": "C:/private"}, _context())
    long_query = runtime.execute("search_notes", {"query": "x" * 501}, _context())

    assert extra["status"] == "error"
    assert long_query["status"] == "error"
    assert "C:/private" not in runtime.format_result(extra)


def test_replace_current_note_delegates_base_revision_for_conflict_check(notes):
    calls = []

    def apply_content(base_revision, content):
        calls.append((base_revision, content))
        return {"status": "success"}

    runtime = NoteAgentRuntime(notes, lambda: _snapshot(), apply_content)
    result = runtime.execute(
        "replace_current_note",
        {"base_revision": 3, "content": "# Rewritten"},
        _context(),
    )

    assert result["status"] == "success"
    assert calls == [(3, "# Rewritten")]


def test_replace_current_note_reports_stale_revision_conflict(notes):
    runtime = NoteAgentRuntime(
        notes,
        lambda: _snapshot(revision=4),
        lambda base_revision, _content: (
            {"status": "error", "message": "The note changed at C:/private/vault/note.md."}
            if base_revision != 4 else True
        ),
    )

    result = runtime.execute(
        "replace_current_note",
        {"base_revision": 3, "content": "# Stale"},
        _context(),
    )

    assert result["status"] == "error"
    assert "changed while" in result["data"]["message"]
    assert "C:/private" not in runtime.format_result(result)


def test_write_tools_reject_unknown_fields_and_invalid_revisions(notes):
    runtime = NoteAgentRuntime(notes, lambda: _snapshot(), lambda _revision, _content: True)

    extra = runtime.execute(
        "replace_current_note",
        {"base_revision": 3, "content": "Body", "note_id": 1},
        _context(),
    )
    boolean_revision = runtime.execute(
        "replace_current_note",
        {"base_revision": True, "content": "Body"},
        _context(),
    )

    assert extra["status"] == "error"
    assert boolean_revision["status"] == "error"


def test_cancelled_request_does_not_read_search_or_write(notes):
    calls = []
    token = CancellationToken()
    token.cancel()
    runtime = NoteAgentRuntime(
        notes,
        lambda: calls.append("read") or _snapshot(),
        lambda *_args: calls.append("apply") or True,
        lambda *_args: calls.append("create") or None,
    )

    result = runtime.execute("read_current_note", {}, _context(token))

    assert result["status"] == "error"
    assert calls == []


def test_create_note_uses_callback_and_returns_no_body_or_path(notes):
    calls = []
    created = {"id": 42, "title": "New file", "source_path": "internal/path"}
    runtime = NoteAgentRuntime(
        notes,
        lambda: _snapshot(),
        lambda _revision, _content: True,
        lambda title, content: calls.append((title, content)) or created,
    )

    result = runtime.execute("create_note", {"title": " New file ", "content": "# Draft"}, _context())

    assert calls == [("New file", "# Draft")]
    assert result == {"status": "success", "data": {"id": 42, "title": "New file"}}
    assert "internal/path" not in runtime.format_result(result)


def test_create_note_defaults_to_note_manager(notes):
    runtime = NoteAgentRuntime(notes, lambda: _snapshot(), lambda _revision, _content: True)

    result = runtime.execute("create_note", {"title": "Created", "content": "Body"}, _context())

    assert result["status"] == "success"
    note = notes.get(result["data"]["id"])
    assert note.title == "Created"
    assert note.content == "Body"
