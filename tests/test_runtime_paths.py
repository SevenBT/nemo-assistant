"""Frozen bundles keep resources separate from writable user data."""

from pathlib import Path
import runpy
import sys

import pytest

from app.config import runtime_paths


def test_source_paths_still_use_project_root(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    paths = runpy.run_path(str(Path(runtime_paths.__file__)))
    root = Path(__file__).resolve().parents[1]

    assert paths["BASE_DIR"] == paths["BUNDLE_DIR"] == root
    assert paths["CONFIG_DIR"] == root / "config"
    assert paths["SESSIONS_DIR"] == root / "data" / "sessions"
    assert paths["ASSETS_DIR"] == root / "assets"


@pytest.mark.parametrize("has_bundle_dir", [False, True])
def test_frozen_paths_separate_writable_data_from_resources_without_io(
    tmp_path, monkeypatch, has_bundle_dir
):
    executable_dir = tmp_path / "installed"
    bundle_dir = tmp_path / "unpacked" if has_bundle_dir else executable_dir
    local_app_data = tmp_path / "local-app-data"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(executable_dir / "Nemo Assistant.exe"))
    monkeypatch.setenv("LOCALAPPDATA", str(local_app_data))
    if has_bundle_dir:
        monkeypatch.setattr(sys, "_MEIPASS", str(bundle_dir), raising=False)
    else:
        monkeypatch.delattr(sys, "_MEIPASS", raising=False)

    paths = runpy.run_path(str(Path(runtime_paths.__file__)))

    assert paths["BASE_DIR"] == local_app_data / "Nemo Assistant"
    assert paths["BUNDLE_DIR"] == bundle_dir
    assert paths["CONFIG_DIR"] == local_app_data / "Nemo Assistant" / "config"
    assert paths["SESSIONS_DIR"] == local_app_data / "Nemo Assistant" / "data" / "sessions"
    assert paths["ASSETS_DIR"] == bundle_dir / "assets"
    assert paths["TOOLS_DIR"] == bundle_dir / "tools"
    assert paths["LOGS_DIR"] == local_app_data / "Nemo Assistant" / "logs"
    assert list(tmp_path.iterdir()) == []


def test_frozen_startup_migrates_legacy_data_without_writing_bundle(
    tmp_path, monkeypatch
):
    executable_dir = tmp_path / "installed"
    executable_dir.mkdir()
    legacy_config = executable_dir / "config" / "app_config.json"
    legacy_config.parent.mkdir()
    legacy_config.write_text('{"Window": {"Width": 900}}', encoding="utf-8")
    legacy_data = executable_dir / "data" / "notes.db"
    legacy_data.parent.mkdir()
    legacy_data.write_bytes(b"legacy database")
    legacy_log = executable_dir / "logs" / "nemo.log"
    legacy_log.parent.mkdir()
    legacy_log.write_text("legacy log", encoding="utf-8")
    legacy_crash = executable_dir / "crash.log"
    legacy_crash.write_text("legacy crash", encoding="utf-8")

    local_app_data = tmp_path / "local-app-data"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(executable_dir / "Nemo Assistant.exe"))
    monkeypatch.setenv("LOCALAPPDATA", str(local_app_data))
    paths = runpy.run_path(str(Path(runtime_paths.__file__)))

    assert paths["migrate_legacy_runtime_data"](
        executable_dir, paths["USER_DATA_DIR"]
    ) is True
    destination = local_app_data / "Nemo Assistant"
    assert (destination / "config" / "app_config.json").read_text(encoding="utf-8") == (
        '{"Window": {"Width": 900}}'
    )
    assert (destination / "data" / "notes.db").read_bytes() == b"legacy database"
    assert (destination / "logs" / "nemo.log").read_text(encoding="utf-8") == "legacy log"
    assert (destination / "crash.log").read_text(encoding="utf-8") == "legacy crash"
    assert not (executable_dir / ".legacy-runtime-migrated").exists()
    assert (destination / ".legacy-runtime-migrated").is_file()


def test_legacy_migration_keeps_existing_user_data(tmp_path, monkeypatch):
    executable_dir = tmp_path / "installed"
    (executable_dir / "data").mkdir(parents=True)
    (executable_dir / "data" / "notes.db").write_bytes(b"legacy")
    destination = tmp_path / "user-data" / "Nemo Assistant"
    (destination / "data").mkdir(parents=True)
    (destination / "data" / "notes.db").write_bytes(b"current")

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert runtime_paths.migrate_legacy_runtime_data(executable_dir, destination) is True
    assert (destination / "data" / "notes.db").read_bytes() == b"current"
