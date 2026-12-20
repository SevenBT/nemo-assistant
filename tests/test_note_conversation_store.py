import json

from app.storage.note_conversation_store import NoteConversationStore


def test_note_conversations_are_per_note_and_round_trip(tmp_path):
    store = NoteConversationStore(tmp_path / "vault")
    messages = [
        {"role": "user", "content": "Summarize this note"},
        {"role": "assistant", "content": "A short summary."},
        {"role": "tool", "content": "internal tool result"},
    ]

    store.save(12, messages)

    assert store.load(12) == messages[:2]
    assert store.load(13) == []
    data = json.loads((tmp_path / "vault" / ".nemo" / "conversations" / "12.json").read_text())
    assert data["version"] == 1
    assert len(data["messages"]) == 2
