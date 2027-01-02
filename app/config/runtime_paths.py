"""Application resource and user-data paths.

Importing this module only computes paths. Frozen startup calls
``migrate_legacy_runtime_data`` before configuring logging or loading config.
"""
import os
import shutil
import sys
from pathlib import Path

if getattr(sys, "frozen", False):
    # The executable and its unpacked resources may live in a protected folder.
    # Keep all mutable application state in the per-user local application data
    # directory instead.
    BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        USER_DATA_DIR = Path(local_app_data) / "Nemo Assistant"
    else:
        USER_DATA_DIR = Path.home() / "AppData" / "Local" / "Nemo Assistant"
    BASE_DIR = USER_DATA_DIR
    LEGACY_RUNTIME_DIR = Path(sys.executable).parent
else:
    # app/config/runtime_paths.py stays two package levels below the project root.
    BASE_DIR = Path(__file__).parent.parent.parent
    BUNDLE_DIR = BASE_DIR
    USER_DATA_DIR = BASE_DIR
    LEGACY_RUNTIME_DIR = None

CONFIG_DIR = BASE_DIR / "config"
DATA_DIR = BASE_DIR / "data"
SESSIONS_DIR = DATA_DIR / "sessions"
NOTES_DIR = DATA_DIR / "notes"
NOTES_VAULT_DIR = NOTES_DIR / "vault"
NOTES_IMAGES_DIR = NOTES_DIR / "images"
TRASH_DIR = NOTES_DIR / "trash"
SCREENSHOTS_DIR = DATA_DIR / "screenshots"
LOGS_DIR = BASE_DIR / "logs"
CRASH_LOG_PATH = BASE_DIR / "crash.log"
TOOLS_DIR = BUNDLE_DIR / "tools"
ASSETS_DIR = BUNDLE_DIR / "assets"
NOTE_EDITOR_DIR = BUNDLE_DIR / "resources" / "note_editor"
OCR_MODELS_DIR = BUNDLE_DIR / "resources" / "ocr" / "models"


def _copy_missing_path(source: Path, destination: Path) -> None:
    """Copy a legacy path without replacing data already in the new location."""
    if source.is_dir():
        destination.mkdir(parents=True, exist_ok=True)
        for child in source.iterdir():
            _copy_missing_path(child, destination / child.name)
        return
    if not destination.exists():
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)


def migrate_legacy_runtime_data(
    legacy_dir: Path | str | None = None,
    user_data_dir: Path | str | None = None,
) -> bool:
    """Copy old frozen data beside the executable into the user data directory.

    The migration is intentionally copy-based so an installation directory can
    be read-only. Existing files in the user directory win, and a marker makes
    the operation idempotent after the first successful migration.
    """
    if not getattr(sys, "frozen", False):
        return False

    source_root = Path(legacy_dir) if legacy_dir is not None else LEGACY_RUNTIME_DIR
    destination_root = Path(user_data_dir) if user_data_dir is not None else USER_DATA_DIR
    if source_root is None or source_root.resolve() == destination_root.resolve():
        return False

    marker = destination_root / ".legacy-runtime-migrated"
    if marker.exists():
        return False

    try:
        destination_root.mkdir(parents=True, exist_ok=True)
        for name in ("config", "data", "logs"):
            source = source_root / name
            if source.exists():
                _copy_missing_path(source, destination_root / name)
        legacy_crash_log = source_root / "crash.log"
        if legacy_crash_log.exists():
            _copy_missing_path(legacy_crash_log, destination_root / "crash.log")
        marker.write_text("migrated\n", encoding="utf-8")
    except OSError:
        return False
    return True
