import os
import sqlite3
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from app.storage.db_manager import DatabaseManager
from app.storage.markdown_vault import MarkdownVault, VaultConflictError
from app.storage.note_conversation_store import NoteConversationStore
from app.storage.note_manager import NoteManager


def test_new_markdown_note_is_stored_in_a_file_not_the_notes_row(tmp_path):
    db = DatabaseManager(tmp_path / "notes.db")
    notes = NoteManager(db)

    note = notes.create("Research", "# Draft\n\nBody")
    note = notes.update(note.id, note.title, note.content, tags=["work"])
    path = notes.vault_dir / note.source_path

    assert path.is_file()
    assert notes.get(note.id).content == "# Draft\n\nBody"
    assert "nemo_id:" in path.read_text(encoding="utf-8")
    assert "work" in path.read_text(encoding="utf-8")
    with db.get_connection() as conn:
        row = conn.execute("SELECT content,source_path FROM notes WHERE id=?", (note.id,)).fetchone()
    assert row["content"] == ""
    assert row["source_path"] == note.source_path


def test_crud_search_and_todo_compatibility_apis_share_the_expected_storage(tmp_path):
    db = DatabaseManager(tmp_path / "notes.db")
    notes = NoteManager(db)

    note = notes.create("Planning", "Initial body")
    todo = notes.create("Ship feature", "Release body", note_type="todo")
    updated = notes.update(note.id, "Planning", "Updated body", tags=["work"])

    assert updated is not None
    assert notes.get(note.id).content == "Updated body"
    assert [item.id for item in notes.search_notes("updated", tags=["work"])] == [note.id]
    assert [item.id for item in notes.get_notes_by_type("todo")] == [todo.id]

    assert notes.toggle_todo_completed(todo.id) is True
    assert notes.get(todo.id).is_completed is True
    assert notes.vault.read(notes.note_file_path(todo.id)).is_completed is True

    with db.get_connection() as conn:
        rows = conn.execute(
            "SELECT id,content FROM notes WHERE id IN (?,?) ORDER BY id",
            (note.id, todo.id),
        ).fetchall()
    assert [row["content"] for row in rows] == ["", ""]


def test_note_workspace_summaries_do_not_load_markdown_bodies(tmp_path, monkeypatch):
    notes = NoteManager(DatabaseManager(tmp_path / "notes.db"))
    notes.create("Header only", "A long document body")

    def body_read_forbidden(*_args, **_kwargs):
        raise AssertionError("The notebook list should read frontmatter only")

    monkeypatch.setattr(notes.vault, "read", body_read_forbidden)
    summaries = notes.get_note_summaries(note_types=["note"])

    assert len(summaries) == 1
    assert summaries[0].title == "Header only"
    assert summaries[0].content == ""


def test_legacy_database_notes_migrate_with_ids_tags_and_folders(tmp_path):
    db = DatabaseManager(tmp_path / "notes.db")
    with db.get_connection() as conn:
        conn.execute(
            "INSERT INTO folders(name,parent_id,sort_order,created_at) VALUES(?,?,?,?)",
            ("Work", None, 0, "2025-01-01T00:00:00"),
        )
        folder_id = conn.execute("SELECT id FROM folders WHERE name='Work'").fetchone()[0]
        conn.execute(
            """INSERT INTO notes(title,content,note_type,folder_id,created_at,updated_at)
               VALUES(?,?,?,?,?,?)""",
            ("Legacy note", "## Kept\n\nText", "note", folder_id,
             "2024-01-02T03:04:05", "2024-02-03T04:05:06"),
        )
        note_id = conn.execute("SELECT id FROM notes WHERE title='Legacy note'").fetchone()[0]

    notes = NoteManager(db)
    migrated = notes.get(note_id)
    backup = db.db_path.with_name(db.db_path.name + ".pre-vault.bak")
    with sqlite3.connect(backup) as conn:
        original = conn.execute("SELECT content FROM notes WHERE id=?", (note_id,)).fetchone()[0]

    assert migrated.content == "## Kept\n\nText"
    assert original == "## Kept\n\nText"
    assert migrated.source_path == "Work/Legacy note.md"
    assert migrated.created_at == "2024-01-02T03:04:05"
    assert migrated.updated_at == "2024-02-03T04:05:06"
    with db.get_connection() as conn:
        row = conn.execute("SELECT content FROM notes WHERE id=?", (note_id,)).fetchone()
    assert row["content"] == ""
    assert (notes.vault_dir / migrated.source_path).is_file()


def test_external_markdown_files_are_indexed_and_moves_keep_ids(tmp_path):
    notes = NoteManager(DatabaseManager(tmp_path / "notes.db"))
    external = notes.vault_dir / "Imported.md"
    external.parent.mkdir(parents=True, exist_ok=True)
    external.write_text("# Imported\n\nFrom disk", encoding="utf-8")

    notes.sync_vault()
    imported = next(note for note in notes.get_notes() if note.title == "Imported")
    assert imported.content.replace("\r\n", "\n") == "# Imported\n\nFrom disk"
    assert MarkdownVault(notes.vault_dir).read(external).id == imported.id

    moved = notes.vault_dir / "Projects" / "Imported.md"
    moved.parent.mkdir(parents=True)
    external.rename(moved)
    notes.sync_vault()

    refreshed = notes.get(imported.id)
    assert refreshed is not None
    assert refreshed.source_path == "Projects/Imported.md"
    assert refreshed.content.replace("\r\n", "\n") == "# Imported\n\nFrom disk"


def test_frontmatter_title_does_not_override_filename_in_index_or_reads(tmp_path):
    notes = NoteManager(DatabaseManager(tmp_path / "notes.db"))
    note = notes.create("Filename title", "Body")
    path = notes.vault_dir / note.source_path
    raw = path.read_text(encoding="utf-8")
    path.write_text(
        raw.replace("title: Filename title", "title: External title", 1),
        encoding="utf-8",
    )

    notes.sync_vault()

    summary = next(
        item for item in notes.get_note_summaries(note_types=["note"])
        if item.id == note.id
    )
    loaded = notes.get(note.id)
    header = notes.vault.read_header(path, note_id=note.id)

    assert notes.vault.read(path, note_id=note.id).title == "Filename title"
    assert header.title == "Filename title"
    assert summary.title == "Filename title"
    assert loaded.title == "Filename title"


def test_external_file_manager_move_rehomes_note_assets(tmp_path):
    notes = NoteManager(DatabaseManager(tmp_path / "notes.db"))
    note = notes.create("Move with image", "Body")
    reference = notes.add_note_attachment(note.id, b"picture", "picture.png")
    source = notes.vault_dir / note.source_path
    destination = notes.vault_dir / "Moved" / source.name
    destination.parent.mkdir()
    source.rename(destination)

    notes.sync_vault()

    moved = notes.get(note.id)
    attachment = notes.vault.resolve_attachment(destination, reference)
    assert moved.source_path == "Moved/Move with image.md"
    assert attachment is not None and attachment.read_bytes() == b"picture"


def test_file_updates_search_and_trash_do_not_copy_body_to_sqlite(tmp_path):
    db = DatabaseManager(tmp_path / "notes.db")
    notes = NoteManager(db)
    note = notes.create("Draft", "first version")

    updated = notes.update(note.id, "Draft", "revised keyword")
    assert updated.content == "revised keyword"
    assert notes.search_notes("keyword")[0].id == note.id
    with db.get_connection() as conn:
        row = conn.execute("SELECT content FROM notes WHERE id=?", (note.id,)).fetchone()
    assert row["content"] == ""

    notes.delete(note.id)
    conversations = NoteConversationStore(notes.vault_dir)
    conversations.save(note.id, [{"role": "user", "content": "keep only while recoverable"}])
    trashed = notes.get_trash()[0]
    assert trashed.id == note.id
    assert trashed.content == "revised keyword"
    assert trashed.source_path.startswith(".trash/")
    assert notes.restore(note.id)
    assert notes.get(note.id).content == "revised keyword"
    notes.delete(note.id)
    notes.purge(note.id)
    assert notes.get(note.id) is None
    assert conversations.load(note.id) == []


def test_trash_compatibility_api_counts_restores_and_purges_only_deleted_notes(tmp_path):
    notes = NoteManager(DatabaseManager(tmp_path / "notes.db"))
    active = notes.create("Keep", "Active content")
    first = notes.create("First trash", "First body")
    second = notes.create("Second trash", "Second body")
    notes.delete(first.id)
    notes.delete(second.id)

    assert notes.trash_count() == 2
    assert {note.id for note in notes.get_trash()} == {first.id, second.id}
    assert notes.restore(first.id)
    assert notes.trash_count() == 1

    notes.purge_all()

    assert notes.get(second.id) is None
    assert notes.get(first.id).content == "First body"
    assert notes.get(active.id).content == "Active content"
    assert notes.trash_count() == 0


def test_updating_markdown_note_preserves_embedded_html_and_newlines(tmp_path):
    notes = NoteManager(DatabaseManager(tmp_path / "notes.db"))
    note = notes.create("Markdown syntax test", "")
    content = (
        "---\n"
        "title: Markdown syntax test\n"
        "---\n\n"
        "# Heading\n\n"
        "- [ ] task item\n\n"
        "<div align=\"center\">\n"
        "  <strong>Centered</strong><br>\n"
        "</div>\n\n"
        "<details>\n"
        "<summary>Expand</summary>\n\n"
        "Body\n\n"
        "</details>"
    )

    updated = notes.update(note.id, note.title, content)

    assert updated is not None
    assert updated.content == content
    assert notes.vault.read(notes.note_file_path(note.id)).content == content


def test_legacy_markdown_with_html_is_not_converted_during_migration(tmp_path):
    db = DatabaseManager(tmp_path / "notes.db")
    content = "# Heading\n\n<div>\n  Text<br>\n</div>\n\n- [ ] task"
    with db.get_connection() as conn:
        conn.execute(
            """INSERT INTO notes(title,content,note_type,created_at,updated_at)
               VALUES(?,?,?,?,?)""",
            ("Markdown with HTML", content, "note", "2025-01-01", "2025-01-02"),
        )
        note_id = conn.execute("SELECT id FROM notes WHERE title='Markdown with HTML'").fetchone()[0]

    notes = NoteManager(db)

    migrated = notes.get(note_id)
    assert migrated is not None
    assert migrated.content == content


def test_complete_legacy_html_note_still_migrates_to_markdown(tmp_path):
    db = DatabaseManager(tmp_path / "notes.db")
    content = (
        '<!DOCTYPE HTML PUBLIC "-//W3C//DTD HTML 4.0//EN" '
        '"http://www.w3.org/TR/REC-html40/strict.dtd">\n'
        '<html><head><meta name="qrichtext" content="1" /></head><body>\n'
        "<h1>Legacy heading</h1><p>Legacy <strong>body</strong></p></body></html>"
    )
    with db.get_connection() as conn:
        conn.execute(
            """INSERT INTO notes(title,content,note_type,created_at,updated_at)
               VALUES(?,?,?,?,?)""",
            ("Legacy rich text", content, "note", "2025-01-01", "2025-01-02"),
        )
        note_id = conn.execute("SELECT id FROM notes WHERE title='Legacy rich text'").fetchone()[0]

    notes = NoteManager(db)

    migrated = notes.get(note_id)
    assert migrated is not None
    assert migrated.content == "# Legacy heading\n\nLegacy **body**"


def test_regular_file_move_updates_folder_and_attachment_paths(tmp_path):
    notes = NoteManager(DatabaseManager(tmp_path / "notes.db"))
    note = notes.create("Image note", "![image](old)")
    reference = notes.vault.add_attachment(
        notes.vault_dir / note.source_path, b"image", filename="image.png"
    )
    folder = notes.create_folder("Work")

    notes.move_note_to_folder(note.id, folder.id)

    moved = notes.get(note.id)
    assert moved.folder_id == folder.id
    assert moved.source_path.startswith("Work/")
    attachment = notes.vault.resolve_asset(notes.vault_dir / moved.source_path, reference)
    assert attachment is not None and attachment.read_bytes() == b"image"


def test_duplicate_note_copies_assets_and_uses_a_new_stable_file_id(tmp_path):
    notes = NoteManager(DatabaseManager(tmp_path / "notes.db"))
    note = notes.create("Original", "![image](placeholder)")
    reference = notes.add_note_attachment(note.id, b"image-bytes", "image.png")
    notes.update(note.id, note.title, f"![image]({reference})")

    copied = notes.duplicate(note.id, "Copy")
    copied_path = notes.vault_dir / copied.source_path
    copied_file = notes.vault.read(copied_path)
    copied_reference = f".nemo-assets/{copied.id}/"

    assert copied.id != note.id
    assert copied.title == "Copy"
    assert copied_reference in copied.content
    copied_asset_reference = copied.content.split("(", 1)[1].split(")", 1)[0]
    copied_asset = notes.vault.resolve_asset(copied_path, copied_asset_reference)
    assert copied_asset is not None and copied_asset.read_bytes() == b"image-bytes"
    with notes.db.get_connection() as conn:
        bodies = conn.execute("SELECT content FROM notes WHERE id IN (?,?)", (note.id, copied.id)).fetchall()
    assert [row["content"] for row in bodies] == ["", ""]


def test_legacy_global_images_move_into_note_assets_during_migration(tmp_path, monkeypatch):
    import app.storage.note_manager as note_manager_module

    legacy_images = tmp_path / "legacy-images"
    legacy_images.mkdir()
    (legacy_images / "photo.png").write_bytes(b"legacy-image")
    monkeypatch.setattr(note_manager_module, "NOTES_IMAGES_DIR", legacy_images)
    db = DatabaseManager(tmp_path / "notes.db")
    with db.get_connection() as conn:
        conn.execute(
            """INSERT INTO notes(title,content,note_type,created_at,updated_at)
               VALUES(?,?,?,?,?)""",
            ("With image", "![photo](images/photo.png)", "note", "2025-01-01", "2025-01-02"),
        )
        note_id = conn.execute("SELECT id FROM notes WHERE title='With image'").fetchone()[0]

    notes = NoteManager(db)
    note = notes.get(note_id)
    assert note.content.startswith("![photo](.nemo-assets/")
    reference = note.content.split("(", 1)[1].split(")", 1)[0]
    image = notes.vault.resolve_asset(notes.vault_dir / note.source_path, reference)
    assert image is not None and image.read_bytes() == b"legacy-image"
    with db.get_connection() as conn:
        row = conn.execute("SELECT content FROM notes WHERE id=?", (note_id,)).fetchone()
    assert row["content"] == ""


def test_folder_rename_and_delete_move_files_without_discarding_unmanaged_files(tmp_path):
    notes = NoteManager(DatabaseManager(tmp_path / "notes.db"))
    folder = notes.create_folder("Old")
    note = notes.create("Entry", "Body", folder_id=folder.id)
    unmanaged = notes.vault_dir / "Old" / "keep.txt"
    unmanaged.write_text("keep", encoding="utf-8")

    assert notes.rename_folder(folder.id, "Renamed")
    renamed = notes.get(note.id)
    assert renamed.source_path == "Renamed/Entry.md"
    assert (notes.vault_dir / "Renamed" / "keep.txt").read_text(encoding="utf-8") == "keep"
    notes.delete_folder(folder.id)
    moved = notes.get(note.id)
    assert moved.source_path == "Entry.md"
    assert (notes.vault_dir / "Renamed" / "keep.txt").read_text(encoding="utf-8") == "keep"


def test_nested_folder_rename_updates_descendant_paths_and_note_sources(tmp_path):
    notes = NoteManager(DatabaseManager(tmp_path / "notes.db"))
    parent = notes.create_folder("Parent")
    child = notes.create_folder("Child", parent.id)
    note = notes.create("Entry", "Body", folder_id=child.id)

    assert notes.rename_folder(parent.id, "Renamed")

    folders = {folder.id: folder for folder in notes.get_folders()}
    renamed_note = notes.get(note.id)
    assert folders[parent.id].path == "Renamed"
    assert folders[child.id].path == "Renamed/Child"
    assert renamed_note.source_path == "Renamed/Child/Entry.md"
    assert notes.note_file_path(note.id).is_file()


def test_delete_folder_rejects_a_destination_inside_its_subtree(tmp_path):
    notes = NoteManager(DatabaseManager(tmp_path / "notes.db"))
    parent = notes.create_folder("Parent")
    child = notes.create_folder("Child", parent.id)

    with pytest.raises(ValueError, match="itself or one of its children"):
        notes.delete_folder(parent.id, move_notes_to=child.id)

    assert {folder.id for folder in notes.get_folders()} == {parent.id, child.id}


def test_sync_recovers_note_files_left_in_vault_trash(tmp_path):
    notes = NoteManager(DatabaseManager(tmp_path / "notes.db"))
    note = notes.create("Interrupted deletion", "Recover this body")
    source = notes.vault_dir / note.source_path

    trash_path = notes.vault.delete(source)
    notes.sync_vault()

    trashed = next(item for item in notes.get_trash() if item.id == note.id)
    assert trashed.content == "Recover this body"
    assert trashed.source_path == notes.vault.relative_path(trash_path)


def test_sync_removes_index_row_when_trashed_file_was_purged_first(tmp_path):
    database = DatabaseManager(tmp_path / "notes.db")
    notes = NoteManager(database, vault_dir=tmp_path / "vault")
    note = notes.create("Interrupted purge", "Remove the index too")
    notes.delete(note.id)
    trash_path = notes.vault.resolve_path(notes.get_trash()[0].source_path)

    notes.vault.purge(trash_path)
    notes.sync_vault()

    with database.get_connection() as conn:
        assert conn.execute("SELECT 1 FROM notes WHERE id=?", (note.id,)).fetchone() is None
    assert notes.trash_count() == 0


def test_startup_recovers_purge_after_vault_delete(tmp_path):
    db_path = tmp_path / "notes.db"
    vault_path = tmp_path / "vault"
    notes = NoteManager(DatabaseManager(db_path), vault_dir=vault_path)
    note = notes.create("Recover purge", "Finish the interrupted operation")
    notes.delete(note.id)
    trash_path = notes.vault.resolve_path(notes.get_trash()[0].source_path)
    operation_id = notes._operation_journal.begin(
        "purge",
        {"note_id": note.id, "trash_path": notes.vault.relative_path(trash_path)},
    )
    notes.vault.purge(trash_path)

    recovered = NoteManager(DatabaseManager(db_path), vault_dir=vault_path)

    assert recovered.get(note.id) is None
    assert recovered.trash_count() == 0
    assert not (recovered._operation_journal.root / f"{operation_id}.json").exists()


def test_restore_uses_a_safe_filename_when_the_original_path_was_reused(tmp_path):
    notes = NoteManager(DatabaseManager(tmp_path / "notes.db"))
    deleted = notes.create("Reused", "From trash")
    notes.delete(deleted.id)
    replacement = notes.create("Reused", "Current file")

    assert notes.restore(deleted.id)
    restored = notes.get(deleted.id)
    assert restored.content == "From trash"
    assert restored.source_path == "Reused (2).md"
    assert notes.get(replacement.id).content == "Current file"


def test_note_move_and_rename_update_unique_wiki_and_relative_links(tmp_path):
    notes = NoteManager(DatabaseManager(tmp_path / "notes.db"))
    source = notes.create("Idea", "# Idea\n\n[[Idea#Details]]")
    reference = notes.create(
        "Reference",
        "[[Idea#Details|Open]] and [file](Idea.md?mode=read#Details)",
    )
    folder = notes.create_folder("Projects")

    plan = notes.preview_note_move(source.id, folder.id)
    assert not plan.ambiguous_references
    notes.move_note_to_folder(source.id, folder.id)

    assert notes.get(reference.id).content == (
        "[[Projects/Idea#Details|Open]] and [file](Projects/Idea.md?mode=read#Details)"
    )
    moved = notes.get(source.id)
    assert moved.content == "# Idea\n\n[[Projects/Idea#Details]]"

    renamed = notes.update(moved.id, "New Idea", moved.content, tags=moved.tags)
    assert renamed.source_path == "Projects/New Idea.md"
    renamed_file = notes.vault.read(notes.note_file_path(renamed.id))
    assert renamed_file.title == "New Idea"
    assert renamed_file.frontmatter["title"] == "New Idea"
    assert notes.get(reference.id).content == (
        "[[Projects/New Idea#Details|Open]] and [file](Projects/New%20Idea.md?mode=read#Details)"
    )
    assert notes.get(renamed.id).content == "# Idea\n\n[[Projects/New Idea#Details]]"


def test_same_folder_rename_keeps_note_attachments_and_rejects_missing_folder(tmp_path):
    notes = NoteManager(DatabaseManager(tmp_path / "notes.db"))
    note = notes.create("With image", "![image](image.png)")
    reference = notes.add_note_attachment(note.id, b"image-bytes", "image.png")

    with pytest.raises(ValueError, match="does not exist"):
        notes.move_note_to_folder(note.id, 9999)

    renamed = notes.update(note.id, "Renamed", note.content)
    saved_attachment = notes.vault.resolve_attachment(notes.note_file_path(note.id), reference)
    assert renamed.source_path == "Renamed.md"
    assert saved_attachment.is_file()
    assert saved_attachment.read_bytes() == b"image-bytes"


def test_note_move_reports_files_whose_links_could_not_be_updated(tmp_path, monkeypatch):
    notes = NoteManager(DatabaseManager(tmp_path / "notes.db"))
    source = notes.create("Idea", "# Idea")
    reference = notes.create("Reference", "[[Idea]]")
    reference_path = notes.note_file_path(reference.id)
    folder = notes.create_folder("Projects")
    write = notes.vault.write

    def fail_reference_write(note_file):
        if note_file.path == reference_path:
            raise OSError("Reference file is unavailable")
        return write(note_file)

    monkeypatch.setattr(notes.vault, "write", fail_reference_write)
    plan = notes.move_note_to_folder(source.id, folder.id)

    assert plan.failed_references == [reference_path]
    assert notes.get(source.id).source_path == "Projects/Idea.md"
    assert notes.get(reference.id).content == "[[Idea]]"


def test_prepared_note_move_rejects_stale_link_plan_through_compatibility_api(tmp_path):
    notes = NoteManager(DatabaseManager(tmp_path / "notes.db"))
    source = notes.create("Idea", "# Idea")
    reference = notes.create("Reference", "[[Idea]]")
    folder = notes.create_folder("Projects")

    link_plan = notes.preview_note_move(source.id, folder.id)
    reference_path = notes.note_file_path(reference.id)
    reference_file = notes.vault.read(reference_path)
    notes.vault.write(replace(reference_file, content="Updated externally"))

    with pytest.raises(VaultConflictError, match="changed while the move was being prepared"):
        notes.move_note_to_folder(source.id, folder.id, link_plan=link_plan)

    assert notes.get(source.id).source_path == "Idea.md"


def test_folder_and_note_path_compatibility_apis_keep_vault_paths_consistent(tmp_path):
    notes = NoteManager(DatabaseManager(tmp_path / "notes.db"))
    note = notes.create("Entry", "Body")
    folder = notes.create_folder("Projects")

    source, destination = notes.note_move_paths(note.id, folder.id)
    assert source == notes.note_file_path(note.id)
    assert destination == notes.vault_dir / "Projects" / "Entry.md"
    assert notes.preview_note_move(note.id, folder.id).source_path == source

    notes.move_note_to_folder(note.id, folder.id)

    moved = notes.get(note.id)
    assert moved.folder_id == folder.id
    assert moved.source_path == "Projects/Entry.md"
    assert notes.note_file_path(note.id) == destination


def test_switching_vault_rebuilds_the_markdown_index_from_the_target(tmp_path):
    database = DatabaseManager(tmp_path / "notes.db")
    notes = NoteManager(database, vault_dir=tmp_path / "original-vault")
    notes.create("Original", "Only in the original vault")

    target = tmp_path / "target-vault"
    target_note = MarkdownVault(target).create(42, "Imported", "Loaded from the target vault")

    notes.set_vault_dir(target)

    imported = notes.get(target_note.id)
    assert imported is not None
    assert imported.title == "Imported"
    assert imported.content == "Loaded from the target vault"
    assert notes.get_notes() == [imported]


def _make_dir_link(link: Path, target: Path) -> None:
    if os.name == "nt":
        result = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
        )
        if result.returncode != 0:
            pytest.skip("Directory junction creation is unavailable")
        return
    try:
        link.symlink_to(target, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Directory symlink creation is unavailable")


def _remove_dir_link(path: Path) -> None:
    if os.name == "nt":
        os.rmdir(path)
    else:
        path.unlink()


def test_vault_scan_skips_outside_links_junctions_and_loops(tmp_path):
    notes = NoteManager(DatabaseManager(tmp_path / "notes.db"), vault_dir=tmp_path / "vault")
    folder = notes.create_folder("Inside")
    note = notes.create("Inside note", "Body", folder_id=folder.id)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.md").write_text("private", encoding="utf-8")
    external_link = notes.vault_dir / "external"
    loop_link = notes.vault_dir / "loop"
    created: list[Path] = []
    try:
        _make_dir_link(external_link, outside)
        created.append(external_link)
        _make_dir_link(loop_link, notes.vault_dir)
        created.append(loop_link)

        listed = [path.relative_to(notes.vault_dir).as_posix() for path in notes.vault.list_note_paths()]
        assert listed == [note.source_path]

        notes.sync_vault()
        assert {item.id for item in notes.get_notes()} == {note.id}
        assert [item.title for item in notes.get_notes()] == ["Inside note"]
        assert {folder.path for folder in notes.get_folders()} == {"Inside"}
    finally:
        for link in reversed(created):
            _remove_dir_link(link)


def test_sync_preserves_folders_and_notes_when_part_scan_fails(tmp_path, monkeypatch):
    notes = NoteManager(DatabaseManager(tmp_path / "notes.db"), vault_dir=tmp_path / "vault")
    parent = notes.create_folder("Work")
    child = notes.create_folder("Sub", parent.id)
    note = notes.create("Entry", "Body", folder_id=child.id)
    failing_dir = notes.vault_dir / "Work" / "Sub"

    original_scandir = os.scandir

    def failing_scandir(path):
        try:
            candidate = Path(path)
            if candidate.resolve() == failing_dir.resolve():
                raise PermissionError("simulated unreadable directory")
        except OSError:
            raise
        return original_scandir(path)

    monkeypatch.setattr(os, "scandir", failing_scandir)
    notes.sync_vault()

    assert {folder.id for folder in notes.get_folders()} == {parent.id, child.id}
    assert {folder.path for folder in notes.get_folders()} == {"Work", "Work/Sub"}
    refreshed = notes.get(note.id)
    assert refreshed is not None and refreshed.source_path == "Work/Sub/Entry.md"
    assert [item.id for item in notes.get_notes()] == [note.id]


def test_sync_preserves_everything_when_root_scan_fails(tmp_path, monkeypatch):
    notes = NoteManager(DatabaseManager(tmp_path / "notes.db"), vault_dir=tmp_path / "vault")
    folder = notes.create_folder("Work")
    note = notes.create("Entry", "Body", folder_id=folder.id)
    root = notes.vault_dir

    original_scandir = os.scandir

    def failing_root_scandir(path):
        try:
            candidate = Path(path)
            if candidate.resolve() == root.resolve():
                raise PermissionError("simulated unreadable vault root")
        except OSError:
            raise
        return original_scandir(path)

    monkeypatch.setattr(os, "scandir", failing_root_scandir)
    notes.sync_vault()

    assert {item.id for item in notes.get_folders()} == {folder.id}
    assert {item.path for item in notes.get_folders()} == {"Work"}
    refreshed = notes.get(note.id)
    assert refreshed is not None and refreshed.source_path == "Work/Entry.md"
    assert [item.id for item in notes.get_notes()] == [note.id]
    assert (notes.vault_dir / "Work" / "Entry.md").is_file()
