import json
from pathlib import Path
import re


CATALOG_DIR = Path(__file__).resolve().parents[1] / "resources" / "drawnix-adapter" / "catalog"
ICON_PATH = re.compile(r"icons/[a-z0-9-]+\.json")
VECTOR_PATH = re.compile(r"\s*[Mm][\dMmLlHhVvCcSsQqTtAaZzEe .,+\s-]+")


def test_builtin_canvas_catalog_assets_and_template_references():
    catalog = json.loads((CATALOG_DIR / "catalog.json").read_text(encoding="utf-8"))
    categories, symbols, templates = (
        {entry["id"]: entry for entry in catalog[kind]}
        for kind in ("categories", "symbols", "templates")
    )
    assert len(categories) == len(catalog["categories"])
    assert len(symbols) == len(catalog["symbols"])
    assert len(templates) == len(catalog["templates"])
    for entry in (*categories.values(), *symbols.values(), *templates.values()):
        assert entry["zh"].strip() and entry["en"].strip(), entry["id"]
        if "categories" in entry:
            assert entry["categories"] and set(entry["categories"]) <= categories.keys(), entry["id"]
            assert entry["aliases"] and all(alias.strip() for alias in entry["aliases"]), entry["id"]

    assets = set()
    for symbol in symbols.values():
        asset = symbol["asset"]
        assert ICON_PATH.fullmatch(asset), symbol["id"]
        assets.add(asset)
        paths = json.loads((CATALOG_DIR / asset).read_text(encoding="utf-8"))["paths"]
        assert 1 <= len(paths) <= 64 and sum(map(len, paths)) <= 16000, asset
        assert all(len(path) <= 4096 and VECTOR_PATH.fullmatch(path) for path in paths), asset
    assert assets == {
        path.relative_to(CATALOG_DIR).as_posix() for path in (CATALOG_DIR / "icons").glob("*.json")
    }

    assert {entry["diagram"]["category"] for entry in templates.values()} == categories.keys()
    for template in templates.values():
        diagram = template["diagram"]
        assert diagram["category"] in template["categories"], template["id"]
        assert diagram["direction"] in {"RIGHT", "DOWN"}, template["id"]
        groups = {group["id"]: group for group in diagram.get("groups", [])}
        nodes = {node["id"]: node for node in diagram["nodes"]}
        assert len(groups) == len(diagram.get("groups", [])), template["id"]
        assert len(nodes) == len(diagram["nodes"]) and not groups.keys() & nodes.keys(), template["id"]
        assert nodes and diagram["edges"], template["id"]
        for item in (*groups.values(), *nodes.values()):
            assert item["label"].strip() and item["label_en"].strip(), (template["id"], item["id"])
        for group in groups.values():
            if parent := group.get("parent"):
                assert parent in groups and parent != group["id"] and not groups[parent].get("parent"), group
        for node in nodes.values():
            assert node["symbol_id"] in symbols and ("group" not in node or node["group"] in groups), node
        for edge in diagram["edges"]:
            assert {edge["source"], edge["target"]} <= nodes.keys(), (template["id"], edge)
            if "label" in edge:
                assert edge["label"].strip() and edge["label_en"].strip(), (template["id"], edge)
