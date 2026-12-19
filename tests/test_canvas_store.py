import json

import pytest

from app.storage.canvas_store import CanvasDocumentStore


def test_create_save_load_and_list_documents(tmp_path):
    store = CanvasDocumentStore(tmp_path / "canvases")

    document = store.create("  Team map  ")
    document.elements = [{"id": "node-1", "type": "text", "text": "Hello"}]
    document.viewport = {"zoom": 1.25, "offset": [4, 8]}
    document.theme = {"themeColorMode": "dark"}
    document.conversation = [{"role": "user", "content": "Make a map"}]
    document.assets = ["assets/1a2b.png"]
    updated = store.save(document)

    loaded = store.load(document.document_id)
    assert loaded == updated
    assert loaded.title == "Team map"
    assert loaded.created_at <= loaded.updated_at
    assert store.list_documents() == [loaded]
    assert list(store.directory.glob("*.json")) == [store.directory / f"{document.document_id}.json"]


def test_create_persists_initial_elements_and_conversation(tmp_path):
    store = CanvasDocumentStore(tmp_path / "canvases")
    elements = [{"id": "start", "type": "geometry", "text": "Start"}]
    conversation = [{"role": "user", "content": "Draw a flowchart"}]

    document = store.create("Chat-created diagram", elements=elements, conversation=conversation)
    loaded = store.load(document.document_id)

    assert loaded is not None
    assert loaded.elements == elements
    assert loaded.conversation == conversation


def test_loads_legacy_document_without_theme(tmp_path):
    store = CanvasDocumentStore(tmp_path / "canvases")
    document = store.create("Legacy")
    path = store.directory / f"{document.document_id}.json"
    legacy_data = json.loads(path.read_text(encoding="utf-8"))
    legacy_data.pop("theme")
    path.write_text(json.dumps(legacy_data), encoding="utf-8")

    loaded = store.load(document.document_id)

    assert loaded is not None
    assert loaded.theme is None


def test_loading_legacy_mind_topics_normalizes_and_persists_them(tmp_path):
    store = CanvasDocumentStore(tmp_path / "canvases")
    document = store.create("Legacy mind map")
    document_path = store.directory / f"{document.document_id}.json"
    data = json.loads(document_path.read_text(encoding="utf-8"))
    data["elements"] = [
        {
            "id": "root",
            "type": "mind",
            "data": {"topic": "原来的主节点"},
            "children": [
                {
                    "id": "child",
                    "type": "mind_child",
                    "data": {"topic": "原来的子节点"},
                    "children": [],
                }
            ],
        }
    ]
    document_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    loaded = store.load(document.document_id)

    expected_root_topic = {"type": "paragraph", "children": [{"text": "原来的主节点"}]}
    expected_child_topic = {"type": "paragraph", "children": [{"text": "原来的子节点"}]}
    assert loaded is not None
    assert loaded.elements[0]["data"]["topic"] == expected_root_topic
    assert loaded.elements[0]["children"][0]["data"]["topic"] == expected_child_topic
    persisted = json.loads(document_path.read_text(encoding="utf-8"))
    assert persisted["elements"] == loaded.elements


def test_rename_and_delete_document(tmp_path):
    store = CanvasDocumentStore(tmp_path / "canvases")
    document = store.create("First")

    renamed = store.rename(document.document_id, "Second")
    assert renamed.title == "Second"
    assert store.get(document.document_id).title == "Second"
    assert store.delete(document.document_id)
    assert store.get(document.document_id) is None
    assert not store.delete(document.document_id)


@pytest.mark.parametrize("title", ["", "  ", "x" * 121])
def test_rejects_invalid_title(tmp_path, title):
    store = CanvasDocumentStore(tmp_path / "canvases")

    with pytest.raises(ValueError):
        store.create(title)


@pytest.mark.parametrize("document_id", ["../escape", "A0B1", "not-a-uuid"])
def test_rejects_invalid_document_ids(tmp_path, document_id):
    store = CanvasDocumentStore(tmp_path / "canvases")

    with pytest.raises(ValueError):
        store.get(document_id)
    with pytest.raises(ValueError):
        store.delete(document_id)


def test_load_skips_invalid_documents_and_id_mismatch(tmp_path):
    store = CanvasDocumentStore(tmp_path / "canvases")
    valid = store.create("Valid")
    invalid_id = store.directory / "00000000-0000-0000-0000-000000000001.json"
    invalid_id.write_text(json.dumps({"document_id": "00000000-0000-0000-0000-000000000002"}), encoding="utf-8")
    invalid_schema = store.directory / "00000000-0000-0000-0000-000000000003.json"
    invalid_schema.write_text("{broken", encoding="utf-8")

    assert [item.document_id for item in store.list_documents()] == [valid.document_id]


def test_failed_atomic_replace_keeps_previous_document(tmp_path, monkeypatch):
    store = CanvasDocumentStore(tmp_path / "canvases")
    document = store.create("Before")
    original = (store.directory / f"{document.document_id}.json").read_text(encoding="utf-8")
    original_updated_at = document.updated_at
    document.title = "After"

    def fail_replace(_source, _destination):
        raise OSError("simulated replacement failure")

    monkeypatch.setattr("app.storage.canvas_store.os.replace", fail_replace)
    with pytest.raises(OSError, match="simulated"):
        store.save(document)

    path = store.directory / f"{document.document_id}.json"
    assert path.read_text(encoding="utf-8") == original
    assert list(store.directory.glob("*.tmp")) == []
    assert document.updated_at == original_updated_at


@pytest.mark.parametrize(
    "asset",
    [
        "../outside.png",
        "assets/../../outside.png",
        "/outside.png",
        "C:/outside.png",
        "assets\\outside.png",
        "assets//outside.png",
    ],
)
def test_rejects_asset_references_outside_document_assets(tmp_path, asset):
    store = CanvasDocumentStore(tmp_path / "canvases")
    document = store.create("With asset")
    document.assets = [asset]

    with pytest.raises(ValueError, match="document assets directory"):
        store.save(document)
