"""Build or sync the pinned Drawnix web application into Nemo bundle resources."""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PINNED_COMMIT = "b138ff867943ddff6c4c79560e10ab6ee3b5600e"
RESOURCE_DIR = ROOT / "drawnix"
ADAPTER_SOURCE = ROOT / "resources" / "drawnix-adapter" / "nemo-canvas.tsx"
DESKTOP_MENU_PATCH = ADAPTER_SOURCE.with_name("desktop-menu.patch")
CATALOG_SOURCE = ADAPTER_SOURCE.with_name("catalog")
RESOURCE_MARKER = "NEMO_DRAWNIX_RESOURCES.json"
QWEBCHANNEL_SCRIPT = '<script src="qrc:///qtwebchannel/qwebchannel.js"></script>'
ANALYTICS_SCRIPT = re.compile(
    r"\s*<script\b(?=[^>]*\bsrc=[\"']https://cloud\.umami\.is/)[^>]*>\s*</script>",
    re.IGNORECASE,
)


def sanitize_index_html(index_html: str) -> str:
    sanitized, removed = ANALYTICS_SCRIPT.subn("", index_html)
    if removed != 1:
        raise ValueError(
            "Expected exactly one upstream Umami script in Drawnix index.html, "
            f"found {removed}"
        )
    if "qrc:///qtwebchannel/qwebchannel.js" not in sanitized:
        head_end = re.search(r"</head\s*>", sanitized, re.IGNORECASE)
        if head_end is None:
            raise ValueError("Drawnix index.html is missing the closing head tag")
        sanitized = (
            sanitized[: head_end.start()]
            + QWEBCHANNEL_SCRIPT
            + sanitized[head_end.start() :]
        )
    return sanitized


def install_nemo_adapter(source_tree: Path) -> None:
    app_source = source_tree / "apps" / "web" / "src"
    entry = app_source / "main.tsx"
    if not entry.is_file():
        raise FileNotFoundError(f"Drawnix web entry is missing: {entry}")
    if not ADAPTER_SOURCE.is_file():
        raise FileNotFoundError(f"Nemo Drawnix adapter is missing: {ADAPTER_SOURCE}")

    for source in ADAPTER_SOURCE.parent.glob("nemo-*"):
        if source.is_file():
            shutil.copyfile(source, app_source / source.name)
    (app_source / "nemo-canvas-contract.ts").write_text(
        _typescript_contract_module(), encoding="utf-8", newline=""
    )
    entry.write_text("import './nemo-canvas';\n", encoding="utf-8", newline="")


def _typescript_contract_module() -> str:
    root = str(ROOT)
    if root not in sys.path:
        sys.path.insert(0, root)
    from app.canvas.tool_contract import CANVAS_CONTRACT

    serialized = json.dumps(CANVAS_CONTRACT, ensure_ascii=False, separators=(",", ":"))
    return f"export const CANVAS_CONTRACT = {serialized} as const;\n"


def _is_contained_path(root: Path, relative: str) -> Path:
    candidate = (root / relative).resolve()
    candidate.relative_to(root.resolve())
    return candidate


def _clean_previous_generated_files(destination: Path) -> None:
    marker = destination / RESOURCE_MARKER
    if not destination.exists():
        destination.mkdir(parents=True)
        return
    if not marker.is_file():
        raise FileExistsError(
            f"Refusing to overwrite {destination}: generated resource marker is missing"
        )

    previous = json.loads(marker.read_text(encoding="utf-8"))
    for relative in previous.get("files", []):
        path = _is_contained_path(destination, relative)
        if path.is_file():
            path.unlink()
    for directory in sorted(
        (path for path in destination.rglob("*") if path.is_dir()),
        key=lambda path: len(path.parts),
        reverse=True,
    ):
        try:
            directory.rmdir()
        except OSError:
            pass


def sync_drawnix_dist(
    source_dist: Path,
    destination: Path = RESOURCE_DIR,
    *,
    nemo_adapter: bool = False,
) -> dict[str, object]:
    source_dist = source_dist.resolve()
    destination = destination.resolve()
    if not (source_dist / "index.html").is_file():
        raise FileNotFoundError(f"Drawnix build is missing index.html: {source_dist}")
    if not (source_dist / "assets").is_dir():
        raise FileNotFoundError(f"Drawnix build is missing assets/: {source_dist}")

    files: list[Path] = [source_dist / "index.html"]
    files.extend(path for path in (source_dist / "assets").rglob("*") if path.is_file())
    favicon = source_dist / "favicon.ico"
    if favicon.is_file():
        files.append(favicon)

    relative_files = sorted(path.relative_to(source_dist).as_posix() for path in files)
    _clean_previous_generated_files(destination)
    for relative in relative_files:
        source = source_dist / Path(relative)
        target = _is_contained_path(destination, relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        if relative == "index.html":
            target.write_text(
                sanitize_index_html(source.read_text(encoding="utf-8")),
                encoding="utf-8",
                newline="",
            )
        else:
            shutil.copy2(source, target)

    total_bytes = sum((destination / Path(relative)).stat().st_size for relative in relative_files)
    metadata = {
        "upstream_repository": "https://github.com/plait-board/drawnix",
        "upstream_commit": PINNED_COMMIT,
        "upstream_license": "MIT",
        "nemo_adapter": nemo_adapter,
        "files": relative_files,
        "file_count": len(relative_files),
        "bytes": total_bytes,
    }
    (destination / "LICENSE.txt").write_text(
        "MIT License\n\n"
        "Copyright (c) 2024 Drawnix\n\n"
        "Permission is hereby granted, free of charge, to any person obtaining a copy\n"
        "of this software and associated documentation files (the \"Software\"), to deal\n"
        "in the Software without restriction, including without limitation the rights\n"
        "to use, copy, modify, merge, publish, distribute, sublicense, and/or sell\n"
        "copies of the Software, and to permit persons to whom the Software is\n"
        "furnished to do so, subject to the following conditions:\n\n"
        "The above copyright notice and this permission notice shall be included in all\n"
        "copies or substantial portions of the Software.\n\n"
        "THE SOFTWARE IS PROVIDED \"AS IS\", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR\n"
        "IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,\n"
        "FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE\n"
        "AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER\n"
        "LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,\n"
        "OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE\n"
        "SOFTWARE.\n",
        encoding="utf-8",
        newline="",
    )
    (destination / RESOURCE_MARKER).write_text(
        json.dumps(metadata, indent=2) + "\n", encoding="utf-8"
    )
    return metadata


def sync_adapted_drawnix_dist(
    source_dist: Path,
    destination: Path = RESOURCE_DIR,
) -> dict[str, object]:
    _validate_nemo_adapter_build(source_dist)
    return sync_drawnix_dist(source_dist, destination, nemo_adapter=True)


def build_and_sync(source_checkout: Path, destination: Path = RESOURCE_DIR) -> dict[str, object]:
    source_checkout = source_checkout.resolve()
    commit = subprocess.run(
        ["git", "-C", str(source_checkout), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    if commit != PINNED_COMMIT:
        raise ValueError(
            f"Drawnix checkout must be pinned at {PINNED_COMMIT}, found {commit}"
        )

    archive = subprocess.run(
        ["git", "-C", str(source_checkout), "archive", PINNED_COMMIT],
        check=True,
        capture_output=True,
    ).stdout
    with tempfile.TemporaryDirectory(prefix="nemo-drawnix-build-") as temporary_directory:
        build_tree = Path(temporary_directory) / "source"
        build_tree.mkdir()
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as source_archive:
            source_archive.extractall(build_tree, filter="data")
        install_nemo_adapter(build_tree)
        subprocess.run(
            ["git", "apply", str(DESKTOP_MENU_PATCH)], cwd=build_tree, check=True
        )
        npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
        if npm is None:
            raise FileNotFoundError("npm is required to build the pinned Drawnix source")
        subprocess.run([npm, "ci"], cwd=build_tree, check=True)
        build_environment = os.environ.copy()
        build_environment["NX_DAEMON"] = "false"
        subprocess.run(
            [npm, "run", "build:web"],
            cwd=build_tree,
            check=True,
            env=build_environment,
        )
        build_dist = build_tree / "dist" / "apps" / "web"
        shutil.copytree(CATALOG_SOURCE, build_dist / "assets" / "canvas-catalog")
        shutil.copyfile(
            build_tree / "node_modules" / "elkjs" / "LICENSE.md",
            build_dist / "assets" / "elkjs-LICENSE.md",
        )
        return sync_adapted_drawnix_dist(build_dist, destination)


def _validate_nemo_adapter_build(source_dist: Path) -> None:
    if not (source_dist / "index.html").is_file():
        raise FileNotFoundError(f"Drawnix build is missing index.html: {source_dist}")
    if not (source_dist / "assets").is_dir():
        raise FileNotFoundError(f"Drawnix build is missing assets/: {source_dist}")
    javascript = "\n".join(
        path.read_text(encoding="utf-8", errors="ignore")
        for path in (source_dist / "assets").glob("*.js")
    )
    required_symbols = (
        "nativeCanvas",
        "thumbnailRequested",
        "thumbnailRendered",
        "documentChanged",
        "exportPngRequested",
        "selectionChanged",
        "aiOperationsRequested",
        "aiOperationsApplied",
        "protocolVersion",
        "nemoConvertDiagram",
        "elk-worker",
        "add_mind_child",
        "insertNodes",
    )
    missing = [symbol for symbol in required_symbols if symbol not in javascript]
    if missing:
        raise ValueError(f"Drawnix bundle is missing Nemo adapter symbols: {missing}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source",
        type=Path,
        help="Build from a Drawnix checkout at the pinned commit",
    )
    parser.add_argument(
        "--dist",
        type=Path,
        help="Sync an existing Drawnix production build with the Nemo adapter",
    )
    args = parser.parse_args()
    if bool(args.source) == bool(args.dist):
        parser.error("specify exactly one of --source or --dist")

    metadata = (
        build_and_sync(args.source)
        if args.source
        else sync_adapted_drawnix_dist(args.dist)
    )
    print(
        f"Synced Drawnix {metadata['upstream_commit']}: "
        f"{metadata['file_count']} files, {metadata['bytes']} bytes"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
