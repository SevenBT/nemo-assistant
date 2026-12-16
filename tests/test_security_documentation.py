from pathlib import Path


SECURITY_POLICY_PATHS = (
    Path("docs/en/security-model.md"),
    Path("docs/zh/security-model.md"),
)


def _parse_policy_table(text: str) -> dict[str, str]:
    lines = text.splitlines()
    header_index = lines.index("| Policy ID | Value |")
    policies = {}
    for line in lines[header_index + 2 :]:
        if not line.startswith("|"):
            break
        policy_id, value = (cell.strip() for cell in line.strip("|").split("|"))
        policies[policy_id] = value
    return policies


def test_security_docs_describe_removed_custom_tool_capabilities() -> None:
    expected_phrases = (
        ("no longer supports user-defined script tools", "已停止支持用户自定义脚本工具"),
        ("AI-generated tools", "AI 生成工具"),
        ("does not load user-defined scripts", "不加载用户自定义脚本"),
        ("historical documentation", "仅作历史记录"),
    )

    for path in SECURITY_POLICY_PATHS:
        text = path.read_text(encoding="utf-8").lower()
        for english, chinese in expected_phrases:
            assert english.lower() in text or chinese.lower() in text


def test_security_policy_metadata_only_covers_current_disabled_tool_gate() -> None:
    policy_tables = [
        _parse_policy_table(path.read_text(encoding="utf-8"))
        for path in SECURITY_POLICY_PATHS
    ]

    assert policy_tables == [{"disabled_tool_execution_gate": "true"}] * 2


def test_advanced_generation_documents_are_marked_deprecated() -> None:
    documents = (
        Path("docs/design/workshop-advanced-generation-design.md"),
        Path("docs/superpowers/plans/2026-07-21-workshop-advanced-generation.md"),
    )

    for path in documents:
        text = path.read_text(encoding="utf-8")
        assert text.startswith("> **已废弃（2026-12-15）**")
        assert "已从应用移除" in text
