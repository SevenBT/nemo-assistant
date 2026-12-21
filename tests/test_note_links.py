from pathlib import Path

import pytest

from app.content.note_links import plan_note_link_updates
from app.content.wiki_links import extract_headings


def _plan(root: Path, source: Path, destination: Path, contents: dict[Path, str]):
    for path, content in contents.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return plan_note_link_updates(root, list(contents), source, destination)


def test_rewrites_unique_wiki_links_and_preserves_heading_and_alias(tmp_path):
    root = tmp_path / "vault"
    source = root / "idea.md"
    reference = root / "index.md"
    plan = _plan(
        root,
        source,
        root / "projects" / "idea.md",
        {source: "# Idea\n", reference: "[[idea#Next step|Read this]]\n"},
    )

    assert plan.updates[reference] == "[[projects/idea#Next step|Read this]]\n"
    assert plan.ambiguous_references == []


def test_ambiguous_wiki_filename_is_left_unchanged(tmp_path):
    root = tmp_path / "vault"
    source = root / "first" / "idea.md"
    duplicate = root / "second" / "idea.md"
    reference = root / "index.md"
    plan = _plan(
        root,
        source,
        root / "moved" / "idea.md",
        {
            source: "# First\n",
            duplicate: "# Second\n",
            reference: "[[idea]]\n",
        },
    )

    assert reference not in plan.updates
    assert plan.ambiguous_references == [(reference, "idea")]


def test_path_qualified_wiki_link_updates_even_when_titles_repeat(tmp_path):
    root = tmp_path / "vault"
    source = root / "first" / "idea.md"
    duplicate = root / "second" / "idea.md"
    reference = root / "index.md"
    plan = _plan(
        root,
        source,
        root / "moved" / "idea.md",
        {
            source: "# First\n",
            duplicate: "# Second\n",
            reference: "[[first/idea#Part]]\n",
        },
    )

    assert plan.updates[reference] == "[[moved/idea#Part]]\n"
    assert plan.ambiguous_references == []


def test_rewrites_relative_markdown_links_and_images_preserving_suffixes(tmp_path):
    root = tmp_path / "vault"
    source = root / "drafts" / "idea.md"
    reference = root / "index.md"
    plan = _plan(
        root,
        source,
        root / "projects" / "new idea.md",
        {
            source: "# Idea\n",
            reference: (
                "[with extension](drafts/idea.md?mode=read#part)\n"
                "![image](drafts/idea#cover)\n"
            ),
        },
    )

    assert plan.updates[reference] == (
        "[with extension](projects/new%20idea.md?mode=read#part)\n"
        "![image](projects/new%20idea#cover)\n"
    )


def test_rewrites_reference_style_markdown_links(tmp_path):
    root = tmp_path / "vault"
    source = root / "idea.md"
    reference = root / "index.md"
    plan = _plan(
        root,
        source,
        root / "projects" / "idea.md",
        {source: "# Idea\n", reference: "[target]: <idea.md#part> \"Title\"\n"},
    )

    assert plan.updates[reference] == '[target]: <projects/idea.md#part> "Title"\n'


def test_rewrites_self_links_using_the_destination_parent(tmp_path):
    root = tmp_path / "vault"
    source = root / "first" / "idea.md"
    destination = root / "second" / "renamed.md"
    plan = _plan(
        root,
        source,
        destination,
        {source: "[same note](idea.md#top) and [[first/idea]]\n"},
    )

    assert plan.updates[source] == "[same note](renamed.md#top) and [[second/renamed]]\n"


def test_ignores_wiki_and_markdown_links_inside_code(tmp_path):
    root = tmp_path / "vault"
    source = root / "idea.md"
    reference = root / "index.md"
    content = (
        "`[[idea]]` and `[code](idea.md)`\n"
        "````markdown\n[[idea]] [code](idea.md)\n````\n"
        "~~~\n[[idea]]\n~~~\n"
        "[[idea]]\n"
    )
    plan = _plan(
        root,
        source,
        root / "new" / "idea.md",
        {source: "# Idea\n", reference: content},
    )

    expected = content.replace("~~~\n[[idea]]\n~~~", "~~~\n[[idea]]\n~~~")
    expected = expected.rsplit("[[idea]]\n", 1)[0] + "[[new/idea]]\n"
    assert plan.updates[reference] == expected


def test_ignores_external_absolute_and_outside_vault_markdown_links(tmp_path):
    root = tmp_path / "vault"
    source = root / "idea.md"
    reference = root / "index.md"
    content = (
        "[web](https://example.com/idea.md)\n"
        "[root](/idea.md)\n"
        "[outside](../outside/idea.md)\n"
        "[anchor](#idea)\n"
    )
    plan = _plan(
        root,
        source,
        root / "new" / "idea.md",
        {source: "# Idea\n", reference: content},
    )

    assert reference not in plan.updates


def test_source_content_override_is_used_for_unsaved_self_links(tmp_path):
    root = tmp_path / "vault"
    source = root / "idea.md"
    reference = root / "index.md"
    plan = _plan(
        root,
        source,
        root / "projects" / "idea.md",
        {source: "old body", reference: "[[idea]]"},
    )
    overridden = plan_note_link_updates(
        root,
        [source, reference],
        source,
        root / "projects" / "idea.md",
        source_content_override="[self](idea.md) and [[idea]]",
    )

    assert plan.updates[reference] == "[[projects/idea]]"
    assert overridden.updates[source] == "[self](idea.md) and [[projects/idea]]"


def test_rejects_move_outside_vault(tmp_path):
    root = tmp_path / "vault"
    source = root / "idea.md"
    source.parent.mkdir(parents=True)
    source.write_text("# Idea", encoding="utf-8")

    with pytest.raises(ValueError, match="inside the Markdown vault"):
        plan_note_link_updates(root, [source], source, tmp_path / "outside.md")


def test_outline_excludes_tilde_fenced_code_and_keeps_closing_heading_marks():
    content = "# Visible ###\n~~~markdown\n## Example\n~~~\n  ## Child\n"

    assert extract_headings(content) == [(1, "Visible"), (2, "Child")]
