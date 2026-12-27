import re

import re

import pytest
from PyQt6.QtGui import QColor
from qfluentwidgets import Theme

from app.config.config import AppConfig
from app.config.config_migrate import _convert_old_to_new
from app.ui.style import DEFAULT_THEME, THEMES, _blend, _build_custom_qss, themes_by_mode


LIST_SELECTORS = ("#sessionList", "#noteList")


def _background_for(qss: str, selector: str) -> str | None:
    qss = re.sub(r"/\*.*?\*/", "", qss, flags=re.DOTALL)
    background = None
    for selectors, declarations in re.findall(r"([^{}]+)\{([^{}]*)\}", qss):
        if selector not in (part.strip() for part in selectors.split(",")):
            continue
        for match in re.finditer(
            r"(?:^|;)\s*background(?:-color)?\s*:\s*([^;]+)", declarations
        ):
            background = match.group(1).strip()
    return background


def _declarations_for(qss: str, selector: str) -> str:
    qss = re.sub(r"/\*.*?\*/", "", qss, flags=re.DOTALL)
    blocks = []
    for selectors, declarations in re.findall(r"([^{}]+)\{([^{}]*)\}", qss):
        if selector in (part.strip() for part in selectors.split(",")):
            blocks.append(declarations)
    return "\n".join(blocks)


SIDE_PANELS = (
    "#chatInterface",
    "#notesInterface",
    "#canvasInterface",
    "#notesWorkspace",
    "#sessionPanel",
    "#noteListPanel",
    "#notesWorkspaceSidebar",
    "#settingsNavigation",
)
CONTENT_SURFACES = (
    "#noteEditorPanel",
)


@pytest.mark.parametrize("theme", THEMES.values(), ids=THEMES.keys())
def test_primary_tab_surfaces_follow_their_theme_roles(qapp, theme: dict) -> None:
    qss = _build_custom_qss(theme)

    assert {
        selector: _background_for(qss, selector)
        for selector in CONTENT_SURFACES
    } == {selector: theme["surface_solid"] for selector in CONTENT_SURFACES}
    assert {
        selector: _background_for(qss, selector)
        for selector in SIDE_PANELS
    } == {selector: theme["surface_raised"] for selector in SIDE_PANELS}


@pytest.mark.parametrize("theme", THEMES.values(), ids=THEMES.keys())
def test_primary_tab_lists_inherit_their_canvas_color(qapp, theme: dict) -> None:
    qss = _build_custom_qss(theme)

    assert {
        selector: _background_for(qss, selector)
        for selector in LIST_SELECTORS
    } == {selector: "transparent" for selector in LIST_SELECTORS}


@pytest.mark.parametrize("theme", THEMES.values(), ids=THEMES.keys())
def test_title_utility_capsule_uses_surface_color(qapp, theme: dict) -> None:
    qss = _build_custom_qss(theme)

    assert _background_for(qss, "#titleUtilityCapsule") == theme["surface_solid"]


def test_shared_content_panels_round_their_top_left_corners(qapp) -> None:
    qss = _build_custom_qss(THEMES[DEFAULT_THEME])
    for selector in ("#chatArea", "#notesWorkspaceEditor", "#canvasLibraryDetails"):
        declarations = _declarations_for(qss, selector)
        assert re.search(r"border-top-left-radius:\s*10px", declarations), selector
        assert re.search(r"border-top:\s*1px solid", declarations), selector
        assert re.search(r"border-left:\s*1px solid", declarations), selector


@pytest.mark.parametrize("theme", THEMES.values(), ids=THEMES.keys())
def test_chat_shell_matches_sidebar_and_content_is_brighter(qapp, theme: dict) -> None:
    qss = _build_custom_qss(theme)
    shell = theme["surface_raised"]
    content = (
        _blend(shell, theme["text"], 0.05)
        if theme["mode"] == Theme.DARK
        else _blend(theme["surface_solid"], shell, 0.55)
    )

    assert _background_for(qss, "#titleBar") == shell
    assert _background_for(qss, "#chatInterface") == shell
    assert _background_for(qss, "#notesInterface") == shell
    assert _background_for(qss, "#canvasInterface") == shell
    assert _background_for(qss, "#notesWorkspace") == shell
    assert _background_for(qss, "#sessionPanel") == shell
    assert _background_for(qss, "#chatArea") == content
    assert _background_for(qss, "#notesWorkspaceEditor") == content
    assert _background_for(qss, "#canvasLibraryDetails") == content
    assert QColor(content).lightness() > QColor(shell).lightness()


def test_pure_white_is_default_and_has_only_grayscale_tokens() -> None:
    theme = THEMES[DEFAULT_THEME]

    assert DEFAULT_THEME == "pure_white"
    assert AppConfig.theme.defaultValue == DEFAULT_THEME
    assert themes_by_mode(False)[0] == DEFAULT_THEME
    for key in (
        "accent", "accent_light", "accent_subtle", "user_bubble",
        "user_bubble_border", "bg", "bg_solid", "surface",
        "surface_solid", "surface_raised", "border", "border_solid",
        "text", "text_secondary", "text_muted", "ai_bubble",
        "ai_bubble_border", "scrollbar", "scrollbar_hover", "selected",
        "hover", "success", "error", "warning",
    ):
        value = theme[key]
        rgba = re.fullmatch(
            r"rgba?\((\d+),\s*(\d+),\s*(\d+)(?:,\s*[\d.]+)?\)",
            value,
        )
        if rgba:
            red, green, blue = map(int, rgba.groups())
        else:
            color = QColor(value)
            assert color.isValid(), key
            red, green, blue = color.red(), color.green(), color.blue()
        assert red == green == blue, key


def test_theme_migration_preserves_saved_choices():
    assert _convert_old_to_new({"window": {}})["Appearance"]["Theme"] == DEFAULT_THEME
    assert _convert_old_to_new({"window": {"theme": "almond"}})["Appearance"]["Theme"] == "almond"


def test_ai_message_has_no_accent_border(qapp) -> None:
    qss = _build_custom_qss(THEMES[DEFAULT_THEME])

    assert "border-left: 3px solid" not in qss


def test_screenshot_toolbar_chrome_is_grayscale_in_pure_white(qapp) -> None:
    from app.ui.screenshot_overlay import SELECTION_ACCENT, _toolbar_style

    qss = _toolbar_style(THEMES[DEFAULT_THEME])
    selection = SELECTION_ACCENT
    assert selection.red() == selection.green() == selection.blue()
    assert "#3388FF" not in qss
