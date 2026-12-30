from types import SimpleNamespace
from unittest.mock import Mock

from app.desktop import runtime as runtime_module
from app.desktop.runtime import DesktopRuntime


def make_runtime():
    scheduler = Mock()
    trace_store = Mock()
    llm_gateway = Mock()
    registry = Mock()
    registry.seed_default_off.return_value = {}
    note_mgr = SimpleNamespace(db=object())
    return DesktopRuntime(
        session_mgr=object(),
        scheduler=scheduler,
        note_mgr=note_mgr,
        trace_store=trace_store,
        llm_gateway=llm_gateway,
        registry=registry,
        memory_mgr=object(),
        consolidator=object(),
        dream=object(),
        canvas_store=object(),
    ), scheduler, trace_store, llm_gateway, registry


def test_runtime_closes_shared_services_once():
    runtime, scheduler, trace_store, llm_gateway, _ = make_runtime()

    runtime.start()
    runtime.close()
    runtime.close()

    scheduler.start.assert_called_once_with()
    scheduler.stop.assert_called_once_with()
    trace_store.prune.assert_called_once_with()
    llm_gateway.close.assert_called_once_with()


def test_runtime_initializes_tools_and_scheduler_bindings(monkeypatch):
    runtime, scheduler, _, _, registry = make_runtime()
    loaded_contexts = []
    monkeypatch.setattr(
        runtime_module,
        "load_builtin_tools",
        lambda context, target: loaded_contexts.append((context, target)),
    )
    monkeypatch.setattr(
        "app.canvas.chat_creation.CreateCanvasFromChatTool",
        lambda store, convert: (store, convert),
    )
    confirm_action = Mock(return_value=True)
    note_created = Mock()
    scheduler_result = Mock()
    conversion = Mock()

    runtime.initialize_tools(
        confirm_action=confirm_action,
        note_created=note_created,
        scheduler_result=scheduler_result,
        canvas_conversion=conversion,
    )

    assert loaded_contexts[0][1] is registry
    assert loaded_contexts[0][0].confirm_action is confirm_action
    assert loaded_contexts[0][0].events.note_created is note_created
    registry.register.assert_called_once()
    registry.apply_saved_states.assert_called_once()
    scheduler.set_tool_manager.assert_called_once_with(registry)
    scheduler.set_result_callback.assert_called_once_with(scheduler_result)
