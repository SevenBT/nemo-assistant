"""Validate the hand-maintained C4 model against generated repository facts."""

from __future__ import annotations

import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ARCHITECTURE_DIR = ROOT / "architecture-docs" / "assistant"
FACTS_PATH = ARCHITECTURE_DIR / "c4-facts.json"
MODEL_PATH = ARCHITECTURE_DIR / "c4-model.json"


def load_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as stream:
        return json.load(stream)


def fact_ids(facts: dict) -> set[str]:
    ids = set()
    for section in ("containers", "data_stores", "external_systems"):
        ids.update(item["id"] for item in facts.get(section, []))
    return ids


def main() -> int:
    facts = load_json(FACTS_PATH)
    model = load_json(MODEL_PATH)
    errors: list[str] = []

    required_sections = ("system", "people", "containers", "external_systems", "relationships", "components", "flows", "code", "excluded", "summary")
    errors.extend(f"missing model section {section}" for section in required_sections if section not in model)

    expected_facts = fact_ids(facts)
    model_elements = {
        item["id"]
        for section in ("people", "containers", "external_systems")
        for item in model.get(section, [])
    }
    covered_facts = set(model_elements)
    for section in ("containers", "external_systems"):
        for item in model.get(section, []):
            covered_facts.update(item.get("facts", []))
    for item in model.get("excluded", []):
        covered_facts.add(item.get("id", ""))
        covered_facts.update(item.get("facts", []))
        if not item.get("reason"):
            errors.append(f"excluded fact {item.get('id', '<unknown>')} has no reason")

    missing = sorted(expected_facts - covered_facts)
    errors.extend(f"uncovered fact {fact_id}" for fact_id in missing)
    unknown = sorted(covered_facts - expected_facts - model_elements)
    errors.extend(f"unknown fact reference {fact_id}" for fact_id in unknown if fact_id)

    component_ids = {
        component_id
        for components in model.get("components", {}).values()
        for component_id in components
    }
    known_ids = model_elements | component_ids
    for index, relationship in enumerate(model.get("relationships", [])):
        for side in ("from", "to"):
            if relationship.get(side) not in known_ids:
                errors.append(f"relationship {index} references unknown {side} {relationship.get(side)}")

    if not model.get("people"):
        errors.append("model has no people")
    if not model.get("flows"):
        errors.append("model has no flows")
    if not model.get("code"):
        errors.append("model has no code views")
    for flow in model.get("flows", []):
        if len(flow.get("scenarios", [])) < 2:
            errors.append(f"flow {flow.get('id')} needs success and failure scenarios")
        for step in flow.get("steps", []):
            for side in ("from", "to"):
                if step.get(side) not in known_ids:
                    errors.append(f"flow {flow.get('id')} references unknown {side} {step.get(side)}")

    if errors:
        for error in errors:
            print(f"ERROR: {error}")
        return 1

    print(
        "Architecture model check passed "
        f"({len(expected_facts)} facts, {len(model.get('flows', []))} flows, {len(model.get('code', []))} code views)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
