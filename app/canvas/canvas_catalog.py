"""Read the same bundled symbol and template catalog as the Canvas editor."""

from __future__ import annotations

from functools import lru_cache
import json
from pathlib import Path
import unicodedata

from app.canvas.tool_contract import MAX_SEARCH_RESULTS
from app.config.runtime_paths import BUNDLE_DIR


CATALOG_RELATIVE_PATH = Path("assets", "canvas-catalog", "catalog.json")
CATALOG_PATH = BUNDLE_DIR / "drawnix" / CATALOG_RELATIVE_PATH
DEFAULT_SEARCH_RESULTS = 10


class CatalogUnavailableError(RuntimeError):
    """The catalog could not be loaded from the editor's installed resources."""


@lru_cache(maxsize=4)
def load_catalog(path: Path = CATALOG_PATH) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("version") != 1:
            raise ValueError("unsupported catalog manifest")
        for key in ("categories", "symbols", "templates"):
            entries = data[key]
            if not isinstance(entries, list):
                raise ValueError(f"invalid catalog {key}")
            ids: set[str] = set()
            for item in entries:
                if not isinstance(item, dict):
                    raise ValueError(f"invalid catalog entry in {key}")
                for field in ("id", "en", "zh"):
                    if not isinstance(item.get(field), str) or not item[field].strip():
                        raise ValueError(f"invalid catalog {field} in {key}")
                if item["id"] in ids:
                    raise ValueError(f"duplicate catalog ID in {key}")
                ids.add(item["id"])
                if key != "categories" and any(
                    not isinstance(item.get(field), list)
                    or any(not isinstance(value, str) for value in item[field])
                    for field in ("categories", "aliases")
                ):
                    raise ValueError(f"invalid catalog metadata in {key}")
    except (OSError, KeyError, ValueError) as exc:
        raise CatalogUnavailableError("The Canvas symbol and template catalog could not be loaded.") from exc
    return data


def _normalize(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).lower().split())


def search_catalog(
    catalog: dict,
    *,
    query: str = "",
    kind: str | None = None,
    category: str | None = None,
    limit: int = DEFAULT_SEARCH_RESULTS,
) -> dict:
    categories = [
        {field: item[field] for field in ("id", "zh", "en")}
        for item in catalog["categories"]
    ]
    if category is not None and all(item["id"] != category for item in categories):
        raise ValueError("Unknown Canvas library category. Search without a category to list available categories.")
    normalized = _normalize(query)
    tokens = normalized.split()
    matches = []
    for entry_kind, entries in (("symbol", catalog["symbols"]), ("template", catalog["templates"])):
        if kind is not None and entry_kind != kind:
            continue
        for entry in entries:
            if category is not None and category not in entry["categories"]:
                continue
            names = [_normalize(value) for value in (entry["id"], entry["zh"], entry["en"], *entry["aliases"])]
            fields = [*names, *entry["categories"]]
            if any(not any(token in field for field in fields) for token in tokens):
                continue
            rank = 2
            if normalized in names:
                rank = 0
            elif any(name.startswith(normalized) for name in names):
                rank = 1
            item = {
                "kind": entry_kind,
                "id": entry["id"],
                "zh": entry["zh"],
                "en": entry["en"],
                "categories": entry["categories"],
                "version": entry.get("version", catalog["version"]),
            }
            matches.append((rank, item))
    matches.sort(key=lambda match: match[0])
    return {
        "version": catalog["version"],
        "categories": categories,
        "items": [item for _, item in matches[:limit]],
        "has_more": len(matches) > limit,
    }
