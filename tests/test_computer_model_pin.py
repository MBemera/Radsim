"""Computer use always runs on one fixed model: DeepSeek V4.1 Flash 1214."""

import sys
import types

import pytest

from radsim.computer import model as pin


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    from radsim import agent_tool_handlers as handlers

    for name in ("print_info", "print_error", "print_warning"):
        monkeypatch.setattr(handlers, name, lambda *a, **k: None)
    if "openai" not in sys.modules:
        monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(OpenAI=lambda **k: object()))


def test_no_key_gives_a_clear_error(monkeypatch):
    monkeypatch.setattr("radsim.config.get_provider_api_key", lambda provider: None)
    with pytest.raises(pin.ComputerModelUnavailable) as caught:
        pin.computer_use_client()
    assert "OPENROUTER_API_KEY" in str(caught.value)
    assert pin.COMPUTER_USE_MODEL_NAME in str(caught.value)


def test_client_is_pinned_and_cannot_be_switched(monkeypatch):
    monkeypatch.setattr("radsim.config.get_provider_api_key", lambda provider: "sk-test")
    client = pin.computer_use_client()
    assert client.model == "deepseek/deepseek-v4.1-flash-1214"
    client.model = "openai/gpt-5"
    assert client.model == pin.COMPUTER_USE_MODEL_ID
    pin.check_pinned(client)
    # Whatever model a caller asks for, the request goes to the pinned model.
    kwargs = client._apply_reasoning({"model": "openai/gpt-5", "extra_body": {"x": 1}})
    assert kwargs["model"] == pin.COMPUTER_USE_MODEL_ID
    assert kwargs["extra_body"]["reasoning"] == {"enabled": False}
    assert kwargs["extra_body"]["x"] == 1


def test_check_pinned_refuses_other_models():
    class Other:
        model = "anthropic/claude"

    with pytest.raises(pin.ComputerModelUnavailable):
        pin.check_pinned(Other())


def test_main_model_gets_a_task_tool_and_the_pinned_model_gets_the_screen():
    from radsim.live.agent import computer_tool_definition
    from radsim.tools.definitions import SCREEN_TOOL_DEFINITION, TOOL_DEFINITIONS

    main = next(d for d in TOOL_DEFINITIONS if d["name"] == "computer")
    assert list(main["input_schema"]["properties"]) == ["task"]
    assert "DeepSeek V4.1 Flash 1214" in main["description"]
    assert computer_tool_definition() is SCREEN_TOOL_DEFINITION
    assert "actions" in SCREEN_TOOL_DEFINITION["input_schema"]["properties"]


def test_handler_runs_the_task_on_the_pinned_model(monkeypatch):
    from radsim import agent_tool_handlers as handlers

    seen = {}

    class FakeClient:
        model = pin.COMPUTER_USE_MODEL_ID

    class FakeLive:
        def __init__(self, client, session, intent, approve=None, on_event=None):
            seen["client"] = client
            seen["task"] = intent.snapshot()[0]

        def run(self, wait_s=None):
            return {"success": True, "text": "done", "turns": [{}]}

    monkeypatch.setattr(pin, "computer_use_client", lambda: FakeClient())
    monkeypatch.setattr("radsim.live.agent.LiveAgent", FakeLive)
    monkeypatch.setattr("radsim.tools.computer.get_session", lambda: object())
    monkeypatch.setattr(handlers, "ask_confirmation", lambda *a, **k: "yes")

    class Host(handlers.AgentToolHandlersMixin):
        COMPUTER_LEASE_SECONDS = 1800

    host = Host()
    result = handlers_call(host, {"task": "open the settings"})
    assert result["success"] is True
    assert result["model"] == pin.COMPUTER_USE_MODEL_NAME
    assert isinstance(seen["client"], FakeClient)
    assert seen["task"] == "open the settings"


def handlers_call(host, tool_input):
    from radsim import agent_tool_handlers as handlers

    return handlers.AgentToolHandlersMixin._handle_computer(host, tool_input)


def test_handler_reports_missing_key(monkeypatch):
    def refuse():
        raise pin.ComputerModelUnavailable("Computer use runs only on DeepSeek V4.1 Flash 1214. Add OPENROUTER_API_KEY")

    monkeypatch.setattr(pin, "computer_use_client", refuse)
    result = handlers_call(type("H", (), {"COMPUTER_LEASE_SECONDS": 1800})(), {"task": "x"})
    assert result["success"] is False
    assert "OPENROUTER_API_KEY" in result["error"]
