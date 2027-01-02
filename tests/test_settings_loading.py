"""Settings navigation feedback and deferred heavy-page loading."""

from types import SimpleNamespace

from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QWidget

import app.ui.settings_pages.api_page as api_page_module
import app.ui.settings_pages.tools_page as tools_page_module
import app.ui.settings_window as settings_window_module
from app.ui.settings_pages.api_page import ApiPage
from app.ui.settings_pages.archived_page import ArchivedPage
from app.ui.settings_pages.tools_page import ToolsPage
from app.ui.settings_pages.trash_page import TrashPage


class _Config:
    def __init__(self, values):
        self.values = values

    def get(self, item):
        return self.values[item]

    def set(self, item, value):
        self.values[item] = value

    def save(self):
        pass


def test_settings_window_shows_lightweight_frame_before_building_page(
    qapp, qtbot, monkeypatch, tmp_path,
):
    class _WindowConfig:
        settingsWidth = "settingsWidth"
        settingsHeight = "settingsHeight"
        settingsPage = "settingsPage"

        def __init__(self):
            self.values = {
                "settingsWidth": 920,
                "settingsHeight": 640,
                "settingsPage": 4,
            }

        def get(self, item):
            return self.values[item]

        def set(self, item, value):
            self.values[item] = value

        def save(self):
            pass

    config = _WindowConfig()
    monkeypatch.setattr(settings_window_module, "cfg", config)
    window = settings_window_module.SettingsWindow()
    qtbot.addWidget(window)
    assert isinstance(window._stack.currentWidget(), QWidget)
    created = []

    def build(page_id):
        created.append(page_id)
        return QWidget(window)

    monkeypatch.setattr(window, "_create_page", build)
    window._nav.setCurrentRow(0)
    assert window._stack.currentWidget() is window._placeholder
    assert window._stack.currentWidget() is not window._pages["hotkeys"]
    assert created == []
    qtbot.waitUntil(lambda: "appearance" in window._pages)
    assert created == ["appearance"]
    assert window._stack.currentWidget() is window._pages["appearance"]
    assert window._stack.indexOf(window._placeholder) < 0
    assert window._stack.count() == 2

    window._nav.setCurrentRow(1)
    assert window._stack.currentWidget() is window._placeholder
    window._nav.setCurrentRow(2)
    assert window._stack.currentWidget() is window._placeholder
    qtbot.waitUntil(lambda: "api" in window._pages)
    assert created == ["appearance", "api"]
    assert window._stack.currentWidget() is window._pages["api"]


def test_archived_and_trash_pages_build_rows_incrementally(qtbot):
    sessions = [SimpleNamespace(id=f"s-{i}", title=f"Archived {i}", source="manual") for i in range(30)]
    notes = [SimpleNamespace(id=i, title=f"Trashed {i}", note_type="note") for i in range(30)]

    class Sessions:
        def get_archived_sessions(self):
            return list(sessions)

    class Notes:
        def get_trash(self):
            return list(notes)

    for page in (ArchivedPage(Sessions()), TrashPage(Notes())):
        qtbot.addWidget(page)
        assert page._list.count() == 30
        assert page._list.itemWidget(page._list.item(0)) is not None
        assert len(page._pending_rows) > 0
        hidden_pending = len(page._pending_rows)
        qtbot.wait(20)
        assert len(page._pending_rows) == hidden_pending
        page.resize(640, 420)
        page.show()
        qtbot.waitUntil(lambda: not page._pending_rows, timeout=2000)
        assert page._list.count() == 30
        assert all(
            page._list.itemWidget(page._list.item(index)) is not None
            for index in range(page._list.count())
        )


def test_api_and_tools_pages_defer_keyring_reads_until_shown(qtbot, monkeypatch):
    keyring_calls = []

    def provider_key(provider):
        keyring_calls.append(("api", provider))
        return f"secret-{provider}"

    def search_key():
        keyring_calls.append(("search",))
        return "secret-search"

    sentinels = {
        name: object()
        for name in (
            "litellmModels", "litellmDefaultModel", "visionSupport", "maxTokens",
            "temperature", "topP", "systemPrompt", "searchProvider", "toolStates",
            "saveDir",
        )
    }
    values = {
        sentinels["litellmModels"]: [
            {"id": "m1", "name": "Model 1", "provider": "openai"},
            {"id": "m2", "name": "Model 2", "provider": "deepseek"},
        ],
        sentinels["litellmDefaultModel"]: "m1",
        sentinels["visionSupport"]: "auto",
        sentinels["maxTokens"]: 4096,
        sentinels["temperature"]: 0.7,
        sentinels["topP"]: 1.0,
        sentinels["systemPrompt"]: "",
        sentinels["searchProvider"]: "ddg",
        sentinels["toolStates"]: {},
        sentinels["saveDir"]: "",
    }
    config = _Config(values)
    for name, sentinel in sentinels.items():
        setattr(config, name, sentinel)
    monkeypatch.setattr(api_page_module, "cfg", config)
    monkeypatch.setattr(api_page_module, "get_litellm_provider_api_key", provider_key)
    monkeypatch.setattr(tools_page_module, "cfg", config)
    monkeypatch.setattr(tools_page_module, "get_search_api_key", search_key)

    api_page = ApiPage()
    qtbot.addWidget(api_page)
    tools_page = ToolsPage()
    qtbot.addWidget(tools_page)
    assert keyring_calls == []

    api_page.resize(520, 480)
    api_page.show()
    qtbot.waitUntil(
        lambda: len([call for call in keyring_calls if call[0] == "api"]) == 2,
        timeout=2000,
    )
    assert api_page._ll_provider_keys["openai"].text() == "secret-openai"
    assert api_page._ll_provider_keys["deepseek"].text() == "secret-deepseek"

    tools_page.resize(520, 480)
    tools_page.show()
    qtbot.waitUntil(lambda: ("search",) in keyring_calls, timeout=2000)
    assert tools_page._search_key.text() == "secret-search"


def _key_pages_config(monkeypatch, providers=("openai", "deepseek")):
    names = (
        "litellmModels", "litellmDefaultModel", "visionSupport", "maxTokens",
        "temperature", "topP", "systemPrompt", "searchProvider", "toolStates",
        "saveDir",
    )
    sentinels = {name: object() for name in names}
    values = {
        sentinels["litellmModels"]: [
            {"id": f"m-{provider}", "name": provider, "provider": provider}
            for provider in providers
        ],
        sentinels["litellmDefaultModel"]: f"m-{providers[0]}",
        sentinels["visionSupport"]: "auto",
        sentinels["maxTokens"]: 4096,
        sentinels["temperature"]: 0.7,
        sentinels["topP"]: 1.0,
        sentinels["systemPrompt"]: "",
        sentinels["searchProvider"]: "tavily",
        sentinels["toolStates"]: {},
        sentinels["saveDir"]: "",
    }
    config = _Config(values)
    for name, sentinel in sentinels.items():
        setattr(config, name, sentinel)
    monkeypatch.setattr(api_page_module, "cfg", config)
    monkeypatch.setattr(tools_page_module, "cfg", config)
    return config


class _FakeKeyStore:
    def __init__(self, provider_keys=None, search_key="secret-search"):
        self.provider_keys = dict(provider_keys or {})
        self.search_key = search_key
        self.get_calls = []
        self.set_calls = []

    def get_provider(self, provider):
        self.get_calls.append(provider)
        return self.provider_keys.get(provider, "")

    def set_provider(self, provider, key):
        self.set_calls.append((provider, key))
        self.provider_keys[provider] = key

    def get_search(self):
        self.get_calls.append("search")
        return self.search_key

    def set_search(self, key):
        self.set_calls.append(("search", key))
        self.search_key = key


def _install_key_store(monkeypatch, store):
    monkeypatch.setattr(api_page_module, "get_litellm_provider_api_key", store.get_provider)
    monkeypatch.setattr(api_page_module, "set_litellm_provider_api_key", store.set_provider)
    monkeypatch.setattr(tools_page_module, "get_search_api_key", store.get_search)
    monkeypatch.setattr(tools_page_module, "set_search_api_key", store.set_search)


def _focus_and_edit(widget, text):
    widget.setFocus()
    widget.selectAll()
    QTest.keyClicks(widget, text)


def _focus_and_clear(widget):
    widget.setFocus()
    widget.selectAll()
    QTest.keyClick(widget, Qt.Key.Key_Backspace)


def _finish_editing(widget):
    QTest.keyClick(widget, Qt.Key.Key_Return)


def test_api_keys_are_not_written_when_deferred_read_has_not_finished(qtbot, monkeypatch):
    _key_pages_config(monkeypatch)
    store = _FakeKeyStore({"openai": "secret-openai", "deepseek": "secret-deepseek"})
    _install_key_store(monkeypatch, store)

    page = ApiPage()
    qtbot.addWidget(page)
    page.resize(520, 480)
    page.show()
    page._key_timer.stop()
    assert store.get_calls == []
    page.hide()
    qtbot.wait(15)
    page.save()
    page.close()
    assert store.get_calls == []
    assert store.set_calls == []
    assert store.provider_keys == {
        "openai": "secret-openai",
        "deepseek": "secret-deepseek",
    }

    page.show()
    qtbot.waitUntil(
        lambda: all(page._ll_provider_loaded.get(p) for p in ("openai", "deepseek")),
        timeout=2000,
    )
    assert sorted(store.get_calls) == ["deepseek", "openai"]
    for provider in ("openai", "deepseek"):
        _finish_editing(page._ll_provider_keys[provider])
    page.save()
    assert store.set_calls == []
    assert store.provider_keys["openai"] == "secret-openai"
    assert store.provider_keys["deepseek"] == "secret-deepseek"


def test_api_keys_keep_typed_input_and_intentional_clear(qtbot, monkeypatch):
    _key_pages_config(monkeypatch, providers=("openai", "deepseek"))
    store = _FakeKeyStore({"openai": "secret-openai", "deepseek": "secret-deepseek"})
    _install_key_store(monkeypatch, store)

    page = ApiPage()
    qtbot.addWidget(page)
    page.resize(520, 480)
    page.show()
    page._key_timer.stop()
    openai = page._ll_provider_keys["openai"]
    _focus_and_edit(openai, "typed-before-load")
    assert page._ll_provider_dirty["openai"] is True
    # Let the deferred loader continue: it must skip the edited provider.
    page._key_timer.start()
    qtbot.waitUntil(lambda: page._ll_provider_loaded.get("deepseek"), timeout=2000)
    assert "openai" not in store.get_calls
    assert openai.text() == "typed-before-load"
    _finish_editing(openai)
    assert store.set_calls == [("openai", "typed-before-load")]
    page.save()
    assert store.set_calls == [("openai", "typed-before-load")]
    assert store.provider_keys["openai"] == "typed-before-load"
    assert store.provider_keys["deepseek"] == "secret-deepseek"

    deepseek = page._ll_provider_keys["deepseek"]
    assert deepseek.text() == "secret-deepseek"
    _focus_and_clear(deepseek)
    _finish_editing(deepseek)
    assert store.set_calls[-1] == ("deepseek", "")
    assert store.provider_keys["deepseek"] == ""
    get_count = len(store.get_calls)
    page.hide()
    page.show()
    qtbot.wait(20)
    assert len(store.get_calls) == get_count
    assert deepseek.text() == ""
    page.save()
    assert store.set_calls[-1] == ("deepseek", "")

    # Clearing while still unloaded must not delete the stored key; the
    # deferred read restores the displayed value afterwards.
    store2 = _FakeKeyStore({"openai": "stored-openai"})
    _install_key_store(monkeypatch, store2)
    _key_pages_config(monkeypatch, providers=("openai",))
    page2 = ApiPage()
    qtbot.addWidget(page2)
    page2.resize(520, 480)
    page2.show()
    page2._key_timer.stop()
    unloaded = page2._ll_provider_keys["openai"]
    _focus_and_edit(unloaded, "temp")
    _focus_and_clear(unloaded)
    _finish_editing(unloaded)
    page2.save()
    assert store2.set_calls == []
    assert store2.provider_keys == {"openai": "stored-openai"}
    qtbot.waitUntil(lambda: unloaded.text() == "stored-openai", timeout=2000)
    assert store2.provider_keys == {"openai": "stored-openai"}


def test_tools_search_key_deferred_reads_never_delete_or_overwrite(qtbot, monkeypatch):
    _key_pages_config(monkeypatch)
    store = _FakeKeyStore(search_key="secret-search")
    _install_key_store(monkeypatch, store)

    page = ToolsPage()
    qtbot.addWidget(page)
    page.resize(520, 480)
    page.show()
    page._search_key_timer.stop()
    page.hide()
    qtbot.wait(15)
    page.save()
    assert store.get_calls == []
    assert store.set_calls == []
    assert store.search_key == "secret-search"

    page.show()
    qtbot.waitUntil(lambda: store.get_calls == ["search"], timeout=2000)
    assert page._search_key.text() == "secret-search"
    _finish_editing(page._search_key)
    page.save()
    assert store.set_calls == []
    assert store.search_key == "secret-search"

    _focus_and_clear(page._search_key)
    _finish_editing(page._search_key)
    assert store.set_calls == [("search", "")]
    assert store.search_key == ""
    page.hide()
    page.show()
    qtbot.wait(20)
    assert store.get_calls == ["search"]
    assert page._search_key.text() == ""
    page.save()
    assert store.set_calls == [("search", "")]

    # Typing before the deferred read completes keeps the typed value.
    store2 = _FakeKeyStore(search_key="stored-search")
    _install_key_store(monkeypatch, store2)
    page2 = ToolsPage()
    qtbot.addWidget(page2)
    page2.resize(520, 480)
    page2.show()
    page2._search_key_timer.stop()
    _focus_and_edit(page2._search_key, "typed-search")
    page2._load_search_key()
    assert store2.get_calls == []
    assert page2._search_key.text() == "typed-search"
    _finish_editing(page2._search_key)
    assert store2.set_calls == [("search", "typed-search")]
    assert store2.search_key == "typed-search"
    page2.save()
    assert store2.set_calls == [("search", "typed-search")]

    # Clearing while unloaded keeps the stored key and restores it after read.
    store3 = _FakeKeyStore(search_key="stored-again")
    _install_key_store(monkeypatch, store3)
    page3 = ToolsPage()
    qtbot.addWidget(page3)
    page3.resize(520, 480)
    page3.show()
    page3._search_key_timer.stop()
    _focus_and_edit(page3._search_key, "temp")
    _focus_and_clear(page3._search_key)
    _finish_editing(page3._search_key)
    page3.save()
    assert store3.set_calls == []
    assert store3.search_key == "stored-again"
    qtbot.waitUntil(lambda: page3._search_key.text() == "stored-again", timeout=2000)
    assert store3.set_calls == []
