"""The live loop's stream design: delta frames, a warm prompt cache, restarts.

Skydive gets its speed from one continuous stream instead of a
screenshot loop. RadSim's model takes text and images, so the loop copies
the parts it can: send only the changed part of the screen, keep the
history append-only so the provider's prompt cache holds, warm that cache
while the user talks, and restart a step at once when the user changes
what they said (before anything has run).
"""

import json
import struct
import sys
import threading
import time
import types

import pytest

from radsim.computer.session import ComputerSession
from radsim.live.intent import IntentStream
from tests.test_computer_use import FakeScreen, solid


@pytest.fixture
def session(tmp_path):
    return ComputerSession(FakeScreen(), audit_path=tmp_path / "audit.jsonl", stop_file=tmp_path / "stop")


def _png_size(result):
    import base64

    data = base64.b64decode(result["_image"]["data"])
    return struct.unpack(">II", data[16:24])


def _look(session):
    return session.run({"actions": [{"action": "screenshot"}], "mode": "fast", "screenshot": "always"})


# -- delta frames -------------------------------------------------------------


def test_only_the_changed_part_of_the_screen_is_sent(session):
    session.delta_frames = True
    session.force_keyframe = True
    first = _look(session)
    assert "delta_box" not in first and _png_size(first) == (200, 100)  # a full frame first
    assert session.force_keyframe is False

    clicked = session.run({"actions": [{"action": "click", "x": 50, "y": 50}], "mode": "fast", "screenshot": "auto"})
    x1, y1, x2, y2 = clicked["delta_box"]
    assert x1 <= 45 and y1 <= 45 and x2 >= 55 and y2 >= 55  # holds the whole change
    width, height = _png_size(clicked)
    assert (width, height) == (x2 - x1, y2 - y1) and width * height < 200 * 100 / 4
    assert "full-screenshot coordinates" in clicked["note"]

    same = _look(session)
    assert same.get("unchanged") and "_image" not in same  # nothing new: nothing sent

    session.backend.frame = solid(200, 100, (200, 0, 0))  # the whole screen changed
    whole = _look(session)
    assert "delta_box" not in whole and _png_size(whole) == (200, 100)


def test_a_forced_full_frame_and_delta_mode_off(session):
    _look(session)
    session.run({"actions": [{"action": "click", "x": 50, "y": 50}], "mode": "fast", "screenshot": "auto"})
    assert "delta_box" not in _look(session)  # delta mode is off unless live mode turns it on
    session.delta_frames = True
    session.backend.click(120, 60)
    session.force_keyframe = True
    assert "delta_box" not in _look(session)


# -- models for the loop ----------------------------------------------------------


class StepModel:
    """Clicks once per step for `steps` steps, then says it is done."""

    def __init__(self, steps):
        self.steps = steps
        self.seen = []
        self.warm = []

    def chat(self, messages, system_prompt=None, tools=None, max_tokens=None, request_options=None):
        self.warm.append((json.loads(json.dumps(messages)), max_tokens))
        return {"content": [], "usage": {"input_tokens": 900, "cache_read_input_tokens": 0}}

    def stream_chat(self, messages, system_prompt=None, tools=None, max_tokens=None, request_options=None):
        self.seen.append(json.loads(json.dumps(messages)))
        n = len(self.seen)
        if n > self.steps:
            yield {"type": "final_response", "response": {"content": [{"type": "text", "text": "Done."}]}}
            return
        tool_input = {"mode": "fast", "actions": [{"action": "click", "x": 10 + 15 * n, "y": 20}]}
        yield {"type": "tool_input_delta", "id": f"c{n}", "name": "computer", "partial_json": json.dumps(tool_input)}
        usage = {"input_tokens": 1000 + n, "cache_read_input_tokens": 900}
        yield {"type": "final_response", "response": {
            "content": [{"type": "tool_use", "id": f"c{n}", "name": "computer", "input": tool_input}], "usage": usage}}


def _agent(session, model, intent, **kwargs):
    from radsim.live.agent import LiveAgent

    return LiveAgent(model, session, intent, **kwargs)


# -- a warm prompt cache ------------------------------------------------------------


def test_each_request_starts_with_the_whole_request_before_it(session):
    intent = IntentStream()
    intent.push("click along the top row", final=True)
    model = StepModel(steps=5)
    result = _agent(session, model, intent, warm=False).run(wait_s=1)
    assert result["success"] and len(model.seen) == 6
    for before, after in zip(model.seen, model.seen[1:], strict=False):
        assert after[: len(before)] == before  # append-only: the cached prefix is reused
    images = [b for m in model.seen[-1] for b in (m["content"] if isinstance(m["content"], list) else []) if b.get("type") == "image"]
    assert len(images) == 6 and all(b.get("_delta") for b in images[1:])  # one full frame, then changed parts


def test_the_cache_is_warmed_while_the_user_is_still_talking(session):
    intent = IntentStream(pause_s=5)
    model = StepModel(steps=0)

    def speak():
        intent.push("open the")
        time.sleep(0.3)
        intent.push("open the downloads folder", final=True)

    talker = threading.Thread(target=speak)
    talker.start()
    agent = _agent(session, model, intent, warm=True)
    result = agent.run(wait_s=2)
    talker.join()
    assert result["success"]
    for _ in range(50):
        if agent.warm_info:
            break
        time.sleep(0.01)
    (warm_messages, max_tokens), = model.warm
    assert max_tokens == 1 and len(warm_messages) == 1  # only the screen, sent before the request was ready
    assert model.seen[0][0] == warm_messages[0]  # the real request starts the same way: a cache hit
    assert agent.warm_info["input_tokens"] == 900


def test_no_warm_up_when_the_request_is_already_there(session):
    intent = IntentStream()
    intent.push("open the downloads folder", final=True)
    model = StepModel(steps=0)
    _agent(session, model, intent, warm=True).run(wait_s=1)
    assert model.warm == []


def test_cache_numbers_are_kept_per_step(session):
    intent = IntentStream()
    intent.push("click it", final=True)
    agent = _agent(session, StepModel(steps=2), intent, warm=False)
    agent.run(wait_s=1)
    assert agent.turns[0]["cached_tokens"] == 900 and agent.turns[0]["input_tokens"] == 1001


def test_one_session_key_per_client(monkeypatch, session):
    from radsim.computer import model as pin

    if "openai" not in sys.modules:
        monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(OpenAI=lambda **k: object()))
    monkeypatch.setattr("radsim.config.get_provider_api_key", lambda provider: "sk-test")
    client = pin.computer_use_client()
    assert "session_id" not in client._apply_reasoning({"extra_body": {}})["extra_body"]
    intent = IntentStream()
    _agent(session, client, intent)
    key = client.session_key
    assert key and key.startswith("radsim-live-")
    _agent(session, client, intent)
    assert client.session_key == key  # the same host for every run, so even the system prompt stays cached
    assert client._apply_reasoning({"extra_body": {}})["extra_body"]["session_id"] == key


# -- restart when the user changes what they said ------------------------------


class SlowThinker:
    """First call: writes text slowly (no action). Later calls: done at once."""

    def __init__(self):
        self.seen = []
        self.closed = False

    def stream_chat(self, messages, system_prompt=None, tools=None, max_tokens=None, request_options=None):
        self.seen.append(json.loads(json.dumps(messages)))
        if len(self.seen) == 1:
            try:
                for _ in range(40):
                    time.sleep(0.02)
                    yield {"type": "text_delta", "text": "."}
                yield {"type": "final_response", "response": {"content": [{"type": "text", "text": "Old plan."}]}}
            finally:
                self.closed = True
            return
        yield {"type": "final_response", "response": {"content": [{"type": "text", "text": "Done."}]}}


def test_a_step_restarts_when_the_user_says_more_before_anything_ran(session):
    intent = IntentStream()
    intent.push("open the downloads folder,")
    model = SlowThinker()

    def speak():
        time.sleep(0.15)
        intent.push("open the downloads folder, and sort it by date", final=True)

    talker = threading.Thread(target=speak)
    talker.start()
    agent = _agent(session, model, intent, warm=False)
    result = agent.run(wait_s=1)
    talker.join()
    assert result["success"] and result["text"] == "Done."
    assert model.closed  # the old request was stopped, not read to the end
    assert agent.turns[0].get("restarted") and agent.turns[0]["model_ms"] < 700
    second = model.seen[1]
    assert second[: len(model.seen[0])] == model.seen[0]  # the restart reuses the cached prefix
    assert "sort it by date" in second[-1]["content"][0]["text"]
    assert not any(m["role"] == "assistant" for m in second)  # nothing from the stopped reply


def test_no_restart_once_an_action_has_run(session):
    from tests.test_computer_live import FakeModel

    intent = IntentStream()
    intent.push("click the box and then,")
    model = FakeModel([{"action": "click", "x": 10, "y": 10}, {"action": "click", "x": 30, "y": 30}], char_s=0.01)

    def speak():
        for _ in range(300):  # after the first click has run
            if any(e[0] == "click" for e in session.backend.events):
                break
            time.sleep(0.005)
        intent.push("click the box and then the one next to it", final=True)

    talker = threading.Thread(target=speak)
    talker.start()
    agent = _agent(session, model, intent, warm=False)
    result = agent.run(wait_s=1)
    talker.join()
    assert result["success"]
    assert not any(t.get("restarted") for t in agent.turns)
    clicks = [e for e in session.backend.events if e[0] == "click"]
    assert len(clicks) == 2  # each action ran once


def test_small_wording_changes_do_not_restart(session):
    from radsim.live.agent import LiveAgent

    intent = IntentStream()
    intent.push("open the downloads folder")
    agent = LiveAgent(StepModel(steps=0), session, intent)
    agent._intent_block()
    intent.push("open the downloads folder now")  # one new word
    assert not agent._should_restart({})
    intent.push("open the downloads folder now and sort it")
    assert agent._should_restart({})
    agent.restarts = 2
    assert not agent._should_restart({})  # at most two restarts in a row


# -- a refused step still shows the fresh screen ------------------------------------


def test_a_stale_refusal_carries_its_screenshot():
    from radsim.live.agent import _image_block

    result = {"success": False, "stale": True, "_image": {"media_type": "image/png", "data": "eA=="}}
    assert _image_block(result)["type"] == "image"
