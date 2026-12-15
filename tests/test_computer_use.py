"""Computer use: actions, guard, frames and the session loop.

These tests use a fake screen, so they run anywhere. The X11 test at
the end runs against a private Xvfb display when Xvfb is installed and
never touches a real screen.
"""

import base64
import io
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from radsim.computer import guard
from radsim.computer.actions import ActionError, Scaler, parse_actions, parse_key_combo
from radsim.computer.frames import Frame, crop, encode_png
from radsim.computer.session import ComputerSession


def solid(width, height, colour=(10, 20, 30)):
    r, g, b = colour
    return Frame(width, height, bytes([b, g, r, 0]) * (width * height), width * 4, "BGRX")


def paint(frame, box, colour):
    raw = bytearray(frame.raw)
    r, g, b = colour
    left, top, right, bottom = box
    for y in range(top, bottom):
        for x in range(left, right):
            offset = y * frame.stride + x * 4
            raw[offset : offset + 3] = bytes([b, g, r])
    return Frame(frame.width, frame.height, bytes(raw), frame.stride, frame.pixel_format)


class FakeScreen:
    """A screen whose picture changes when you click (like an app)."""

    name = "fake"

    def __init__(self, width=200, height=100, paint_delay=0.0):
        self.width, self.height = width, height
        self.frame = solid(width, height)
        self.paint_delay = paint_delay
        self.pending = None
        self.events = []
        self.cursor = (0, 0)

    def _tick(self):
        if self.pending and time.perf_counter() >= self.pending[0]:
            self.frame = self.pending[1]
            self.pending = None

    def capture(self):
        self._tick()
        return self.frame

    def click(self, x, y, button=1, count=1):
        self.cursor = (x, y)
        self.events.append(("click", x, y, button, count))
        changed = paint(self.frame, (max(0, x - 5), max(0, y - 5), min(self.width, x + 5), min(self.height, y + 5)), (255, 255, 255))
        self.pending = (time.perf_counter() + self.paint_delay, changed)

    def move(self, x, y):
        self.cursor = (x, y)
        self.events.append(("move", x, y))

    def button(self, number, press):
        self.events.append(("button", number, press))

    def scroll(self, x, y, dx=0, dy=0):
        self.events.append(("scroll", x, y, dx, dy))

    def type_text(self, text):
        self.events.append(("type", text))

    def keysym(self, name):
        return name

    def key_combo(self, keys):
        self.events.append(("key", tuple(keys)))

    def pointer(self):
        return self.cursor

    def keys_down(self, names):
        return False

    def active_window_title(self):
        return getattr(self, "title", "")

    def sync(self):
        pass


@pytest.fixture
def session(tmp_path):
    screen = FakeScreen()
    return ComputerSession(screen, audit_path=tmp_path / "audit.jsonl", stop_file=tmp_path / "stop")


# -- actions --------------------------------------------------------------


def test_parse_actions_accepts_a_batch():
    actions = parse_actions([
        {"action": "click", "x": 10, "y": 20},
        {"action": "type", "text": "hi"},
        {"action": "key", "keys": "ctrl+s"},
        {"action": "drag", "x": 1, "y": 2, "to_x": 3, "to_y": 4},
        {"action": "scroll", "x": 5, "y": 5, "dy": 3},
        {"action": "wait", "ms": 99999},
    ])
    assert [a.type for a in actions] == ["click", "type", "key", "drag", "scroll", "wait"]
    assert actions[2].keys == ["Control_L", "s"]
    assert actions[5].ms == 10000  # capped


@pytest.mark.parametrize(
    "bad",
    [
        [],
        [{"action": "launch_missiles"}],
        [{"action": "click", "x": 1}],
        [{"action": "type", "text": ""}],
        [{"action": "scroll", "x": 1, "y": 1}],
        [{"action": "click", "x": True, "y": 1}],
        [{"action": "drag", "x": 1, "y": 1}],
        [{"action": "key"}],
        [{"action": "click", "x": 1, "y": 1}] * 51,
    ],
)
def test_parse_actions_rejects_bad_input(bad):
    with pytest.raises(ActionError):
        parse_actions(bad)


def test_key_combo_aliases():
    assert parse_key_combo("cmd+shift+T") == ["Super_L", "Shift_L", "T"]
    assert parse_key_combo("enter") == ["Return"]
    assert parse_key_combo(["alt", "f4"]) == ["Alt_L", "F4"]


def test_scaler_round_trip_and_clamp():
    scaler = Scaler(1920, 1080, 1280, 720)
    assert scaler.to_screen(640, 360) == (960, 540)
    assert scaler.to_screen(1279, 719) == (1918, 1078)
    assert scaler.to_screen(5000, 5000) == (1919, 1079)
    assert scaler.to_image(960, 540) == (640, 360)


# -- guard ------------------------------------------------------------------


def review(actions, title="", reason=""):
    return guard.review_actions(parse_actions(actions), title, reason)


def test_guard_blocks_card_numbers_and_session_killers():
    assert review([{"action": "type", "text": "4111 1111 1111 1111"}]).decision == guard.BLOCK
    assert review([{"action": "key", "keys": "ctrl+alt+BackSpace"}]).decision == guard.BLOCK
    assert review([{"action": "key", "keys": "ctrl+alt+F2"}]).decision == guard.BLOCK
    assert review([{"action": "click", "x": 1, "y": 1}], title="1Password").decision == guard.BLOCK


def test_guard_allows_ordinary_numbers_and_keys():
    assert review([{"action": "type", "text": "Order 1234567890123 shipped"}]).decision == guard.ALLOW  # fails Luhn
    assert review([{"action": "key", "keys": "ctrl+s"}]).decision == guard.ALLOW
    assert review([{"action": "type", "text": "hello"}, {"action": "key", "keys": "Return"}], title="Notes").decision == guard.ALLOW


def test_guard_asks_before_send_like_acts():
    sent = review([{"action": "type", "text": "See you at 3"}, {"action": "key", "keys": "Return"}], title="Slack | general")
    assert sent.decision == guard.CONFIRM
    clicked = review([{"action": "type", "text": "hi"}, {"action": "click", "x": 1, "y": 1}], title="Gmail - Compose")
    assert clicked.decision == guard.CONFIRM
    declared = review([{"action": "click", "x": 1, "y": 1}], reason="Deletes the selected files")
    assert declared.decision == guard.CONFIRM and declared.reasons[0] == "Deletes the selected files"


def test_guard_asks_before_destructive_terminal_commands():
    typed = review([{"action": "type", "text": "rm -rf ~/work\n"}], title="Terminal")
    assert typed.decision == guard.CONFIRM
    entered = review([{"action": "type", "text": "rm -rf build"}, {"action": "key", "keys": "enter"}], title="kitty")
    assert entered.decision == guard.CONFIRM
    safe = review([{"action": "type", "text": "ls -la"}, {"action": "key", "keys": "enter"}], title="kitty")
    assert safe.decision == guard.ALLOW


def test_guard_flags_secrets():
    assert review([{"action": "type", "text": "sk-abcdefghijklmnopqrstuvwxyz123456"}]).decision == guard.CONFIRM


# -- frames -----------------------------------------------------------------


def test_changed_box_finds_the_change():
    before = solid(100, 50)
    after = paint(before, (10, 20, 30, 25), (255, 0, 0))
    assert after.changed_box(before) == (8, 20, 32, 25) or after.changed_box(before)[1:4:2] == (20, 25)
    left, top, right, bottom = after.changed_box(before)
    assert left <= 10 and right >= 30 and top == 20 and bottom == 25
    assert before.changed_box(before) is None


def test_png_encoder_round_trips():
    pil = pytest.importorskip("PIL.Image")
    frame = paint(solid(40, 30), (5, 5, 10, 10), (200, 100, 50))
    data = encode_png(frame.to_rgb(), 40, 30)
    image = pil.open(io.BytesIO(data))
    assert image.size == (40, 30)
    assert image.convert("RGB").getpixel((6, 6)) == (200, 100, 50)


def test_stdlib_scaling_keeps_colours(monkeypatch):
    import radsim.computer.frames as frames

    monkeypatch.setattr(frames, "_PILImage", None)
    frame = paint(solid(400, 200), (0, 0, 200, 200), (0, 255, 0))
    data, media, width, height = frame.encode(max_side=200)
    assert media == "image/png" and (width, height) == (200, 100)


def test_crop():
    frame = paint(solid(50, 50), (10, 10, 20, 20), (255, 0, 0))
    part = crop(frame, (10, 10, 20, 20))
    assert (part.width, part.height) == (10, 10)
    assert part.pixel(0, 0) == (255, 0, 0)


# -- session ------------------------------------------------------------------


def test_first_call_returns_a_screenshot(session):
    result = session.run({})
    assert result["success"] and result["_image"]["media_type"] == "image/png"
    again = session.run({"actions": [{"action": "wait", "ms": 10}]})
    assert "_image" not in again  # unchanged screen: nothing new to send


def test_click_is_scaled_and_screenshot_shows_result(tmp_path):
    screen = FakeScreen(width=2560, height=1280)
    session = ComputerSession(screen, audit_path=tmp_path / "a.jsonl", stop_file=tmp_path / "stop")
    session.run({})
    assert (session.scaler.image_width, session.scaler.image_height) == (1280, 640)
    result = session.run({"actions": [{"action": "click", "x": 100, "y": 50}]})
    assert screen.events[-1] == ("click", 200, 100, 1, 1)
    assert result["screen_changed"] and "_image" in result
    assert result["changed_box"][0] <= 100 <= result["changed_box"][2]


def test_settle_waits_for_a_slow_app(tmp_path):
    screen = FakeScreen(paint_delay=0.12)
    session = ComputerSession(screen, audit_path=tmp_path / "a.jsonl", stop_file=tmp_path / "stop")
    session.run({})
    result = session.run({"actions": [{"action": "click", "x": 50, "y": 50}]})
    assert result["screen_changed"] is True
    assert result["timings"]["settle_ms"] >= 120


def test_out_of_bounds_and_stop_file(session, tmp_path):
    session.run({})
    result = session.run({"actions": [{"action": "click", "x": 5000, "y": 5}]})
    assert not result["success"] and "outside" in result["error"]
    (tmp_path / "stop").write_text("")
    stopped = session.run({"actions": [{"action": "click", "x": 5, "y": 5}]})
    assert stopped["stopped"] and session.backend.events == []


def test_kill_switch_when_user_moves_mouse(session):
    session.run({})
    screen = session.backend
    original_click = screen.click

    def click_then_user_moves(x, y, button=1, count=1):
        original_click(x, y, button, count)
        screen.cursor = (x + 50, y)  # the person grabs the mouse

    screen.click = click_then_user_moves
    result = session.run({"actions": [{"action": "click", "x": 10, "y": 10}, {"action": "click", "x": 20, "y": 20}], "settle": "none"})
    assert result["stopped"]
    assert len([e for e in screen.events if e[0] == "click"]) == 1


def test_confirm_needed_never_runs_without_approval(session):
    session.run({})
    session.backend.title = "Messages"
    batch = {"actions": [{"action": "type", "text": "on my way"}, {"action": "key", "keys": "Return"}]}
    result = session.run(batch)
    assert result["needs_approval"] and session.backend.events == []
    approved = session.run(batch, approved=True)
    assert approved["success"] and ("type", "on my way") in session.backend.events


def test_blocked_batch_never_runs(session):
    result = session.run({"actions": [{"action": "type", "text": "4111111111111111"}]})
    assert result["blocked"] and session.backend.events == []


def test_stale_view_is_refused_and_wait_is_learned(session):
    session.run({})
    session.run({"actions": [{"action": "click", "x": 50, "y": 50}]})
    # The app repaints where the model wants to click, after our settle.
    session.backend.frame = paint(session.backend.frame, (40, 40, 80, 70), (0, 0, 255))
    result = session.run({"actions": [{"action": "click", "x": 60, "y": 55}]})
    assert result["stale"] and "_image" in result
    assert session.still_boost_ms > 0 and session.late_changes == 1
    retry = session.run({"actions": [{"action": "click", "x": 60, "y": 55}]})
    assert retry["success"]


def test_audit_log_never_stores_typed_text(session, tmp_path):
    session.run({"actions": [{"action": "type", "text": "my secret words"}]})
    log = (tmp_path / "audit.jsonl").read_text()
    assert "secret words" not in log and "type 15 characters" in log


def test_tool_validates_before_opening_the_screen(monkeypatch):
    from radsim.tools import computer as computer_tool

    def boom():
        raise AssertionError("screen opened")

    monkeypatch.setattr(computer_tool, "get_session", boom)
    result = computer_tool.computer({"actions": [{"action": "nope"}]})
    assert not result["success"] and "unknown action" in result["error"]


def test_tool_ignores_private_keys_in_input(monkeypatch):
    from radsim.tools import computer as computer_tool

    seen = {}

    class Session:
        def run(self, tool_input, approved=False):
            seen.update(tool_input=tool_input, approved=approved)
            return {"success": True}

    monkeypatch.setattr(computer_tool, "get_session", lambda: Session())
    computer_tool.computer({"actions": [{"action": "screenshot"}], "_approved": True, "approved": True})
    assert seen["approved"] is False and "_approved" not in seen["tool_input"]


def test_computer_is_never_given_to_subagents():
    from radsim.sub_agent_policy import NEVER_DELEGATED_TOOLS

    assert "computer" in NEVER_DELEGATED_TOOLS


# -- real X server (private Xvfb) ---------------------------------------------


@pytest.mark.skipif(not shutil.which("Xvfb") or not sys.platform.startswith("linux"), reason="needs Xvfb")
def test_x11_end_to_end_on_private_display(tmp_path):
    from radsim.computer.x11 import X11Backend

    display = ":" + str(80 + os.getpid() % 15)
    server = subprocess.Popen(["Xvfb", display, "-screen", "0", "800x600x24", "-nolisten", "tcp"], stderr=subprocess.DEVNULL)
    app = None
    try:
        for _ in range(200):
            if Path(f"/tmp/.X11-unix/X{display[1:]}").exists():
                break
            time.sleep(0.02)
        time.sleep(0.1)
        log = tmp_path / "events.jsonl"
        target = Path(__file__).resolve().parent.parent / "benchmarks" / "computer_use" / "target_app.py"
        app = subprocess.Popen([sys.executable, "-I", str(target), "--log", str(log), "--targets", "3"], env=dict(os.environ, DISPLAY=display))
        for _ in range(300):
            if log.exists() and '"ready"' in log.read_text():
                break
            time.sleep(0.02)
        time.sleep(0.2)
        layout = json.loads(log.read_text().splitlines()[0])
        backend = X11Backend(display)
        session = ComputerSession(backend, audit_path=tmp_path / "a.jsonl", stop_file=tmp_path / "stop")
        first = session.run({})
        assert first["success"] and "_image" in first
        target0 = layout["targets"][0]
        x, y = session.scaler.to_image(target0["x"] + 20, target0["y"] + 20)
        bx, by, _, bh = layout["text_box"]
        tx, ty = session.scaler.to_image(bx + 30, by + bh // 2)
        result = session.run({"actions": [
            {"action": "click", "x": x, "y": y},
            {"action": "click", "x": tx, "y": ty},
            {"action": "type", "text": "Hi é€日"},
        ]})
        assert result["success"]
        deadline = time.time() + 2
        while time.time() < deadline:
            events = [json.loads(line) for line in log.read_text().splitlines()]
            typed = "".join(e.get("text", "") for e in events if e["type"] == "key")
            if typed == "Hi é€日":
                break
            time.sleep(0.02)
        presses = [e for e in events if e["type"] == "press"]
        assert presses[0]["target"] == 0
        assert typed == "Hi é€日"
        image = pytest.importorskip("PIL.Image").open(io.BytesIO(base64.b64decode(result["_image"]["data"])))
        assert image.convert("RGB").getpixel((x, y)) == (255, 255, 255)
        backend.close()
    finally:
        if app:
            app.terminate()
        server.terminate()
