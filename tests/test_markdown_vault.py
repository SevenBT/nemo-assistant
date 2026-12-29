from dataclasses import replace
from pathlib import Path

import pytest

from app.storage import markdown_vault as vault_module
from app.storage.markdown_vault import (
    MarkdownVault,
    VaultConflictError,
    VaultFrontmatterError,
    VaultPathError,
)


def test_create_scan_and_read_preserves_markdown_and_todo_metadata(tmp_path):
    vault = MarkdownVault(tmp_path / "vault")
    body = "# 标题\n\n- [ ] 先保存原始 Markdown\n"

    created = vault.create(
        17,
        "  每周计划  ",
        body,
        directory="work/2026",
        tags=["工作", "计划"],
        note_type="todo",
        priority="high",
        due_date="2026-12-31",
        recurrence="weekly",
    )

    loaded = vault.read("work/2026/每周计划.md")
    assert loaded == created
    assert loaded.id == 17
    assert loaded.content == body
    assert loaded.tags == ["工作", "计划"]
    assert loaded.note_type == "todo"
    assert loaded.priority == "high"
    assert loaded.due_date == "2026-12-31"
    assert loaded.recurrence == "weekly"
    assert vault.scan() == [loaded]
    assert vault.relative_path(loaded.path) == "work/2026/每周计划.md"


def test_write_preserves_unknown_frontmatter_fields(tmp_path):
    vault = MarkdownVault(tmp_path / "vault")
    created = vault.create(
        3,
        "Research",
        "Body",
        frontmatter={
            "aliases": ["Paper notes", "资料"],
            "custom": {"reviewed": True, "rank": 4},
        },
    )

    saved = vault.write(replace(created, title="Updated research"))

    assert saved.title == "Research"
    assert saved.frontmatter["aliases"] == ["Paper notes", "资料"]
    assert saved.frontmatter["custom"] == {"reviewed": True, "rank": 4}
    assert saved.frontmatter["nemo_id"] == 3
    assert saved.frontmatter["title"] == "Research"


@pytest.mark.parametrize(
    "frontmatter_title",
    ["title: Another title\n", "title: '   '\n", "title: 7\n", ""],
)
def test_read_and_read_header_use_filename_stem_as_title(
    tmp_path, frontmatter_title
):
    vault = MarkdownVault(tmp_path / "vault")
    path = vault.root / "Filename title.md"
    path.parent.mkdir(parents=True)
    path.write_text(
        f"---\n{frontmatter_title}---\nBody", encoding="utf-8"
    )

    loaded = vault.read(path)
    header = vault.read_header(path)

    assert loaded.title == "Filename title"
    assert header.title == "Filename title"


def test_read_imports_markdown_without_frontmatter_or_id(tmp_path):
    vault = MarkdownVault(tmp_path / "vault")
    path = vault.root / "outside-editor.md"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"# Plain Markdown\n\nSome text.\n")

    note = vault.read(path)

    assert note.id is None
    assert note.title == "outside-editor"
    assert note.content == "# Plain Markdown\n\nSome text.\n"
    registered = vault.write(replace(note, id=41))
    assert registered.id == 41
    assert vault.read(path).id == 41


def test_read_header_extracts_metadata_without_loading_the_body(tmp_path, monkeypatch):
    vault = MarkdownVault(tmp_path / "vault")
    note = vault.create(9, "Header only", "Very large body")
    monkeypatch.setattr(vault, "read", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("body read")))

    header = vault.read_header(note.path)

    assert header.id == 9
    assert header.title == "Header only"
    assert header.content == ""


def test_leading_horizontal_rule_without_frontmatter_remains_body(tmp_path):
    vault = MarkdownVault(tmp_path / "vault")
    path = vault.root / "rule.md"
    path.parent.mkdir(parents=True)
    body = "---\n\nThis is a Markdown horizontal rule.\n"
    path.write_bytes(body.encode("utf-8"))

    assert vault.read(path).content == body


def test_move_delete_restore_and_purge_keep_note_assets_together(tmp_path):
    vault = MarkdownVault(tmp_path / "vault")
    note = vault.create(22, "Map", "![map](asset)")
    reference = vault.add_attachment(note.path, b"image-bytes", filename="map.png")

    moved = vault.move(note.path, "drafts/renamed.md")
    asset = vault.resolve_asset(moved.path, reference)
    assert moved.path == vault.root / "drafts" / "renamed.md"
    assert asset is not None and asset.read_bytes() == b"image-bytes"
    assert not note.path.exists()

    trashed_path = vault.delete(moved.path)
    assert vault.scan() == []
    trashed_note = vault.read(trashed_path)
    trashed_asset = vault.resolve_asset(trashed_path, reference)
    assert trashed_note.id == 22
    assert trashed_asset is not None and trashed_asset.read_bytes() == b"image-bytes"

    restored = vault.restore(trashed_path)
    assert restored.path == moved.path
    assert vault.resolve_asset(restored.path, reference).read_bytes() == b"image-bytes"

    second_trash_path = vault.delete(restored.path)
    assert vault.purge(second_trash_path)
    assert not second_trash_path.exists()
    assert vault.scan() == []


def test_copy_assigns_new_id_and_rewrites_its_asset_references(tmp_path):
    vault = MarkdownVault(tmp_path / "vault")
    original = vault.create(5, "Original", "![photo](.nemo-assets/5/photo.png)")
    original_asset = vault._asset_directory(original.path, original.id)
    original_asset.mkdir(parents=True)
    (original_asset / "photo.png").write_bytes(b"photo")

    copied = vault.copy(original.path, "copies/Copy.md", note_id=6)

    assert copied.id == 6
    assert copied.content == "![photo](.nemo-assets/6/photo.png)"
    copied_asset = vault.resolve_asset(copied.path, ".nemo-assets/6/photo.png")
    assert copied_asset is not None and copied_asset.read_bytes() == b"photo"
    assert vault.read(original.path).id == 5


def test_rejects_paths_outside_vault_and_skips_external_symlinks(tmp_path):
    vault = MarkdownVault(tmp_path / "vault")
    outside = tmp_path / "outside.md"
    outside.write_text("private", encoding="utf-8")

    with pytest.raises(VaultPathError):
        vault.read(outside)
    with pytest.raises(VaultPathError):
        vault.resolve_path("../outside.md")

    link = vault.root / "external.md"
    vault.root.mkdir(parents=True)
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation is unavailable")

    assert vault.scan() == []


def test_move_conflict_leaves_source_and_assets_unchanged(tmp_path):
    vault = MarkdownVault(tmp_path / "vault")
    source = vault.create(1, "Source", "Body")
    destination = vault.create(2, "Destination", "Existing")

    with pytest.raises(VaultConflictError):
        vault.move(source.path, destination.path)

    assert vault.read(source.path).content == "Body"
    assert vault.read(destination.path).content == "Existing"


def test_move_copy_failure_rolls_back_staged_note_and_asset_copies(tmp_path, monkeypatch):
    vault = MarkdownVault(tmp_path / "vault")
    note = vault.create(8, "Source", "Body")
    assets = vault._asset_directory(note.path, note.id)
    assets.mkdir(parents=True)
    (assets / "photo.png").write_bytes(b"photo")
    original_copy = vault_module._copy_path
    calls = 0

    def fail_on_asset(source, destination):
        nonlocal calls
        calls += 1
        if calls == 2:
            original_copy(source, destination)
            raise OSError("simulated asset-copy failure")
        original_copy(source, destination)

    monkeypatch.setattr(vault_module, "_copy_path", fail_on_asset)

    with pytest.raises(OSError, match="simulated asset-copy failure"):
        vault.move(note.path, "new/Source.md")

    assert note.path.read_text(encoding="utf-8").endswith("Body")
    assert (assets / "photo.png").read_bytes() == b"photo"
    assert not (vault.root / "new" / "Source.md").exists()
    assert not any(vault.root.rglob(".nemo-transaction-*"))


def test_failed_atomic_write_keeps_previous_file_intact(tmp_path, monkeypatch):
    vault = MarkdownVault(tmp_path / "vault")
    note = vault.create(12, "Stable", "Old body")

    def fail_replace(source, destination):
        raise OSError("simulated replace failure")

    monkeypatch.setattr(vault_module.os, "replace", fail_replace)
    with pytest.raises(OSError, match="simulated replace failure"):
        vault.write(replace(note, content="New body"))

    assert vault.read(note.path).content == "Old body"
    assert not list(note.path.parent.glob(".nemo-transaction-*"))


def test_invalid_frontmatter_is_reported_without_changing_the_file(tmp_path):
    vault = MarkdownVault(tmp_path / "vault")
    path = vault.root / "broken.md"
    path.parent.mkdir(parents=True)
    raw = "---\nname: [unterminated\n---\nBody\n"
    path.write_text(raw, encoding="utf-8")

    with pytest.raises(VaultFrontmatterError):
        vault.read(path)
    assert path.read_text(encoding="utf-8") == raw
