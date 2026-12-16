"""Live computer use: streaming, intent, the live loop, Linux backends.

Everything here runs without a real screen: a fake screen, a fake model,
a fake Hyprland socket and a fake desktop portal on a private D-Bus. The
Wayland test at the end runs only when RADSIM_TEST_WAYLAND=1 and a
wlroots compositor (for example sway --headless) is running.
"""

import base64
import io
import json
import os
import random
import shutil
import socket
import subprocess
import threading
import time

import pytest

from radsim.computer.frames import Frame
from radsim.computer.session import ComputerSession
from radsim.live.intent import CommandVoiceSource, IntentStream
from radsim.live.stream_parser import ToolInputStream

from tests.test_computer_use import FakeScreen, paint, solid


@pytest.fixture
def session(tmp_path):
    return ComputerSession(FakeScreen(), audit_path=tmp_path / "audit.jsonl", stop_file=tmp_path / "stop")


# -- stream parser ------------------------------------------------------------


def test_stream_parser_returns_each_action_as_soon_as_it_closes():
    parser = ToolInputStream()
    text = json.dumps({"mode": "fast", "actions": [{"action": "click", "x": 1, "y": 2}, {"action": "type", "text": "a}b\"c"}],
                       "confirm_reason": "x"})
    first_action_at = text.index("}") + 1
    events = parser.feed(text[:first_action_at])
    assert ("field", "mode", "fast") in events
    assert ("action", {"action": "click", "x": 1, "y": 2}) in events
    rest = parser.feed(text[first_action_at:]) + parser.finish()
    assert ("action", {"action": "type", "text": 'a}b"c'}) in rest
    assert ("field", "confirm_reason", "x") in rest


def test_stream_parser_survives_any_chunking():
    rng = random.Random(3)
    tool_input = {
        "mode": "default", "screenshot": "auto",
        "actions": [{"action": "click", "x": i, "y": i * 2} for i in range(6)] + [{"action": "type", "text": "[{}],\\\" ok"}],
        "zoom": [1, 2, 3, 4], "confirm_reason": "Sends it",
    }
    text = json.dumps(tool_input)
    for _ in range(100):
        parser, cuts, events = ToolInputStream(), sorted(rng.sample(range(1, len(text)), 12)), []
        for start, end in zip([0] + cuts, cuts + [len(text)]):
            events += parser.feed(text[start:end])
        events += parser.finish()
        assert [e[1] for e in events if e[0] == "action"] == tool_input["actions"]
        fields = {e[1]: e[2] for e in events if e[0] == "field"}
        assert fields == {k: v for k, v in tool_input.items() if k != "actions"}


# -- intent -------------------------------------------------------------------


def test_intent_is_ready_on_a_clause_a_pause_or_the_end():
    now = [0.0]
    intent = IntentStream(clock=lambda: now[0])
    intent.push("open the")
    assert not intent.ready()
    intent.push("open the downloads folder")
    assert not intent.ready()  # four words, no pause yet
    now[0] += 0.4
    assert intent.ready()  # the speaker paused
    intent.push("open the downloads folder,")
    assert intent.ready()  # a clause ended
    intent.push("hi", final=True)
    assert intent.ready() and intent.final


def test_voice_command_lines_build_the_request(tmp_path):
    script = tmp_path / "voice.sh"
    script.write_text("#!/bin/sh\necho 'partial: open the'\necho 'final: open the folder'\necho 'partial: and sort'\necho 'final: and sort it'\n")
    script.chmod(0o755)
    intent = IntentStream()
    source = CommandVoiceSource(str(script), intent)
    source.thread.join(timeout=5)
    text, final, _ = intent.snapshot()
    assert text == "open the folder and sort it" and final


# -- act while the model writes ---------------------------------------------------


def test_stream_runs_actions_before_finish_and_holds_enter_while_speaking(session):
    screen = session.backend
    stream = session.open_stream(mode="fast", partial_intent=True)
    stream.feed({"action": "click", "x": 10, "y": 10})
    assert screen.events and screen.events[0][0] == "click"  # ran at once, before finish()
    stream.feed({"action": "type", "text": "draft"})
    assert stream.feed({"action": "key", "keys": "Return"}) == "held"
    stream.feed({"action": "click", "x": 20, "y": 20})
    result = stream.finish(screenshot="never")
    assert result["needs_approval"] and result["not_run"] == 2
    assert ("key", ("Return",)) not in screen.events
    assert not session._lock.locked()


def test_stream_blocks_at_the_first_unsafe_action(session):
    stream = session.open_stream(mode="fast")
    stream.feed({"action": "type", "text": "hello"})
    assert stream.feed({"action": "type", "text": "4111 1111 1111 1111"}) == "blocked"
    result = stream.finish(screenshot="never")
    assert result["blocked"] and ("type", "4111 1111 1111 1111") not in session.backend.events


def test_stream_needs_a_yes_for_send_like_acts(session):
    session.backend.title = "Slack | general"
    stream = session.open_stream(mode="fast")
    stream.feed({"action": "type", "text": "See you at 3"})
    assert stream.feed({"action": "key", "keys": "Return"}) == "held"
    stream.finish(screenshot="never")
    approved = session.open_stream(mode="fast", approved=True)
    approved.feed({"action": "type", "text": "See you at 3"})
    assert approved.feed({"action": "key", "keys": "Return"}) == "running"
    approved.finish(screenshot="never")


def test_stream_stops_when_the_user_takes_over(session, tmp_path):
    stream = session.open_stream(mode="fast")
    stream.feed({"action": "click", "x": 5, "y": 5})
    (tmp_path / "stop").write_text("")
    assert stream.feed({"action": "click", "x": 50, "y": 50}) == "stopped"
    assert stream.finish(screenshot="never")["stopped"]


# -- the live loop --------------------------------------------------------------------


class FakeModel:
    """Streams one computer call, then says it is done."""

    def __init__(self, actions, stream_deltas=True, char_s=0.0005):
        self.actions = actions
        self.stream_deltas = stream_deltas
        self.char_s = char_s
        self.seen = []
        self.delta_times = []

    def stream_chat(self, messages, system_prompt=None, tools=None, max_tokens=None, request_options=None):
        self.seen.append(json.loads(json.dumps(messages, default=str)))
        if any(b.get("type") == "tool_use" for m in messages if m["role"] == "assistant" for b in m["content"]):
            yield {"type": "final_response", "response": {"content": [{"type": "text", "text": "Done."}]}}
            return
        tool_input = {"mode": "fast", "actions": self.actions}
        text = json.dumps(tool_input)
        if self.stream_deltas:
            for offset in range(0, len(text), 5):
                time.sleep(self.char_s * 5)
                self.delta_times.append(time.perf_counter())
                yield {"type": "tool_input_delta", "id": "c1", "name": "computer", "partial_json": text[offset : offset + 5]}
        yield {"type": "final_response", "response": {"content": [{"type": "tool_use", "id": "c1", "name": "computer", "input": tool_input}]}}


def _agent(session, model, intent, **kwargs):
    from radsim.live.agent import LiveAgent

    return LiveAgent(model, session, intent, **kwargs)


def test_live_agent_acts_while_the_model_is_still_writing(session):
    click_times = []
    screen = session.backend
    original = screen.click

    def timed_click(*args, **kwargs):
        click_times.append(time.perf_counter())
        return original(*args, **kwargs)

    screen.click = timed_click
    model = FakeModel([{"action": "click", "x": 10, "y": 10}] + [{"action": "move", "x": i, "y": i} for i in range(40)], char_s=0.002)
    intent = IntentStream()
    intent.push("click the box", final=True)
    result = _agent(session, model, intent).run(wait_s=1)
    assert result["success"]
    assert click_times and click_times[0] < model.delta_times[-1]  # acted before the reply ended


def test_live_agent_falls_back_when_tool_input_is_not_streamed(session):
    model = FakeModel([{"action": "click", "x": 10, "y": 10}], stream_deltas=False)
    intent = IntentStream()
    intent.push("click the box", final=True)
    assert _agent(session, model, intent).run(wait_s=1)["success"]
    assert any(event[0] == "click" for event in session.backend.events)


def test_live_agent_history_only_grows_until_a_batch_clean_up(session):
    import radsim.live.agent as agent_module
    from radsim.live.agent import LiveAgent

    agent = LiveAgent(FakeModel([]), session, IntentStream())
    image = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "x"}}
    agent.messages = [{"role": "user", "content": [dict(image)]}, {"role": "user", "content": [{"type": "text", "text": "x"}]}]
    for _ in range(agent_module.KEEP_IMAGES - 1):
        agent.messages += [{"role": "assistant", "content": []}, {"role": "user", "content": [dict(image, _delta=True)]}]
    before = [dict(m, content=list(m["content"])) for m in agent.messages]
    assert agent._tidy() is False and agent.messages == before  # same start: the prompt cache holds
    # One more full screenshot, then a delta: the clean-up keeps those two only.
    agent.messages += [{"role": "assistant", "content": []}, {"role": "user", "content": [dict(image)]},
                       {"role": "assistant", "content": []}, {"role": "user", "content": [dict(image, _delta=True)]}]
    assert agent._tidy() is True
    kinds = [(b["type"], bool(b.get("_delta"))) for m in agent.messages if m["role"] == "user" for b in m["content"]]
    assert kinds.count(("image", False)) == 1 and kinds.count(("image", True)) == 1
    assert kinds[-2:] == [("image", False), ("image", True)]


def test_live_agent_starts_early_and_sends_only_after_the_user_finishes(session):
    model = FakeModel([{"action": "click", "x": 10, "y": 10}, {"action": "type", "text": "hi"}, {"action": "key", "keys": "Return"}])
    intent = IntentStream(pause_s=0.05)
    events = session.backend.events

    def speak():
        for words in ("type hi in the", "type hi in the box and", "type hi in the box and press enter"):
            intent.push(words)
            time.sleep(0.2)
        intent.push("type hi in the box and press enter", final=True)

    talker = threading.Thread(target=speak)
    talker.start()
    started = time.perf_counter()
    result = _agent(session, model, intent).run(wait_s=2)
    talker.join()
    assert result["success"]
    assert ("key", ("Return",)) in events
    assert time.perf_counter() - started >= 0.55  # Enter waited for the end of speech
    first_request = model.seen[0][1]["content"][0]["text"]
    assert "still speaking" in first_request  # the first call went out early


def test_changed_box_can_ignore_the_pointer_spot():
    before = solid(100, 50)
    after = paint(before, (40, 10, 44, 14), (255, 255, 255))
    assert after.changed_box(before) == (40, 10, 44, 14)
    assert after.changed_box(before, ignore=[(30, 0, 60, 30)]) is None
    both = paint(after, (80, 40, 90, 45), (0, 255, 0))
    left, top, right, bottom = both.changed_box(before, ignore=[(30, 0, 60, 30)])
    assert (left, top, bottom) == (80, 40, 45) and 90 <= right <= 100  # ignoring works in 16 px steps


# -- Wayland pieces (no compositor needed) ---------------------------------------------


def test_wayland_wire_args_round_trip():
    from radsim.computer.wire import decode_args, encode_args

    data, fds = encode_args("uisf", (7, -3, "seat0", 1.5))
    assert fds == [] and len(data) % 4 == 0
    assert decode_args("uisf", data) == [7, -3, "seat0", 1.5]


def test_keymap_covers_plain_ascii_without_reloading():
    from radsim.computer.wayland import BASE_KEYS, char_keysym, keymap_text

    for char in "Hello, World! 123 #$%&*()[]{}<>?/\\|~`'\"":
        assert char_keysym(char) in BASE_KEYS
    text = keymap_text({9: "Escape", 10: "a", 11: "Control_L"})
    assert "xkb_keymap" in text and "<K10>" in text and "modifier_map Control" in text


def test_hyprland_ipc_reads_window_cursor_and_monitors(tmp_path, monkeypatch):
    from radsim.computer.compositor_ipc import CompositorInfo

    folder = tmp_path / "hypr" / "sig"
    folder.mkdir(parents=True)
    answers = {
        "j/activewindow": {"title": "Inbox", "class": "thunderbird"},
        "j/cursorpos": {"x": 2100, "y": 300},
        "j/monitors": [{"name": "DP-1", "focused": False, "x": 0, "y": 0, "width": 1920, "height": 1080, "scale": 1},
                       {"name": "eDP-1", "focused": True, "x": 1920, "y": 0, "width": 2880, "height": 1800, "scale": 2}],
    }
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(folder / ".socket.sock"))
    server.listen()

    def serve():
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            with conn:
                conn.sendall(json.dumps(answers[conn.recv(100).decode()]).encode())

    threading.Thread(target=serve, daemon=True).start()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("HYPRLAND_INSTANCE_SIGNATURE", "sig")
    try:
        info = CompositorInfo()
        assert info.kind == "hyprland"
        assert info.active_window() == {"title": "Inbox", "class": "thunderbird"}
        assert info.cursor() == (2100, 300)
        assert info.focused_output() == "eDP-1"
        assert info.output_layout("eDP-1") == (1920, 0, 1440, 900)
    finally:
        server.close()


# -- backend chooser ---------------------------------------------------------------


def test_chooser_prefers_wayland_then_x11(monkeypatch):
    from radsim.computer import backend

    monkeypatch.setattr(backend.platform, "system", lambda: "Linux")
    for name in ("RADSIM_COMPUTER_BACKEND", "RADSIM_COMPUTER_DISPLAY", "RADSIM_COMPUTER_WAYLAND_DISPLAY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-1")
    monkeypatch.setenv("DISPLAY", ":0")
    assert backend.detect_backend_name() == "wayland"
    monkeypatch.delenv("WAYLAND_DISPLAY")
    assert backend.detect_backend_name() == "x11"
    monkeypatch.setattr(backend.platform, "system", lambda: "Windows")
    assert backend.detect_backend_name() == "windows"
    with pytest.raises(backend.NoBackend, match="not built yet"):
        backend.open_backend("windows")


def test_chooser_falls_back_to_the_portal_and_explains_xwayland(monkeypatch):
    from radsim.computer import backend, portal, wayland
    from radsim.computer.wire import WaylandError

    def no_wlroots(*args, **kwargs):
        raise WaylandError("This Wayland compositor does not offer zwlr_screencopy_manager_v1.")

    def no_portal(*args, **kwargs):
        raise portal.PortalError("you declined screen sharing")

    monkeypatch.delenv("RADSIM_COMPUTER_BACKEND", raising=False)
    monkeypatch.setattr(backend, "detect_backend_name", lambda: "wayland")
    monkeypatch.setattr(wayland, "WaylandBackend", no_wlroots)
    monkeypatch.setattr(portal, "PortalBackend", no_portal)
    monkeypatch.setenv("DISPLAY", ":0")
    with pytest.raises(backend.NoBackend) as error:
        backend.open_backend()
    message = str(error.value)
    assert "zwlr_screencopy" in message and "declined" in message and "RADSIM_COMPUTER_BACKEND=x11" in message
    sentinel = object()
    monkeypatch.setattr(portal, "PortalBackend", lambda *a, **k: sentinel)
    assert backend.open_backend() is sentinel


# -- D-Bus and the desktop portal (GNOME, KDE) -----------------------------------------


def test_dbus_marshalling_round_trip():
    from radsim.computer.dbus_min import Variant, _Reader, _Writer, split_signature

    signature = "sa{sv}u(ii)ada(ua{sv})"
    values = ["hi", {"a": Variant("u", 3), "nested": Variant("a{sv}", {"z": Variant("b", True)})}, 7, (1, -2), [1.5],
              [(42, {"size": Variant("(ii)", (64, 32))})]]
    writer = _Writer()
    for type_code, value in zip(split_signature(signature), values):
        writer.write(type_code, value)
    reader = _Reader(bytes(writer.data), True)
    decoded = [reader.read(type_code) for type_code in split_signature(signature)]
    assert decoded == ["hi", {"a": 3, "nested": {"z": True}}, 7, (1, -2), [1.5], [(42, {"size": (64, 32)})]]


class FakePortal:
    """Plays org.freedesktop.portal.Desktop on a private session bus."""

    def __init__(self, address, picture):
        from radsim.computer.dbus_min import Bus

        self.bus = Bus(address)
        self.bus.call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "RequestName", "su",
                      ("org.freedesktop.portal.Desktop", 0))
        self.picture = picture
        self.calls = []
        self.running = True
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _respond(self, call, options, results):
        from radsim.computer.dbus_min import Variant

        sender = call.sender.lstrip(":").replace(".", "_")
        path = f"/org/freedesktop/portal/desktop/request/{sender}/{options['handle_token']}"
        self.bus.reply(call, "o", (path,))
        self.bus.emit(path, "org.freedesktop.portal.Request", "Response", "ua{sv}",
                      (0, {key: value if isinstance(value, Variant) else Variant(_sig(value), value) for key, value in results.items()}))

    def _serve(self):
        from radsim.computer.dbus_min import METHOD_CALL, Variant

        versions = {"org.freedesktop.portal.RemoteDesktop": 2, "org.freedesktop.portal.ScreenCast": 4,
                    "org.freedesktop.portal.Screenshot": 2}
        while self.running:
            try:
                call = self.bus.next_message(0.2)
            except Exception:
                return
            if call is None or call.type != METHOD_CALL:
                continue
            member, body = call.member, call.body
            self.calls.append((member, body))
            if member == "Get":
                self.bus.reply(call, "v", (Variant("u", versions.get(body[0], 0)),))
            elif member == "CreateSession":
                self._respond(call, body[-1], {"session_handle": "/org/freedesktop/portal/desktop/session/1/s"})
            elif member in ("SelectDevices", "SelectSources"):
                self._respond(call, body[-1], {})
            elif member == "Start":
                self._respond(call, body[-1], {
                    "streams": Variant("a(ua{sv})", [(42, {"size": Variant("(ii)", (64, 32))})]),
                    "devices": Variant("u", 3), "restore_token": Variant("s", "tok-1"),
                })
            elif member == "Screenshot":
                self._respond(call, body[-1], {"uri": "file://" + str(self.picture)})
            elif member.startswith("Notify"):
                self.bus.reply(call, "", ())  # RadSim waits for each reply to keep input in order

    def stop(self):
        self.running = False
        self.thread.join(timeout=2)
        self.bus.close()


def _sig(value):
    return {str: "s", int: "u", bool: "b"}[type(value)]


@pytest.fixture
def private_bus(tmp_path):
    if not shutil.which("dbus-daemon"):
        pytest.skip("dbus-daemon is not installed")
    address = tmp_path / "bus"
    proc = subprocess.Popen(["dbus-daemon", "--session", "--nofork", f"--address=unix:path={address}"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(100):
        if address.exists():
            break
        time.sleep(0.02)
    yield str(address)
    proc.terminate()
    proc.wait(timeout=5)


def test_portal_backend_drives_input_through_remote_desktop(private_bus, tmp_path, monkeypatch):
    from PIL import Image

    from radsim.computer import portal
    from radsim.computer.dbus_min import Bus

    picture = tmp_path / "shot.png"
    monkeypatch.setattr(portal, "TOKEN_FILE", tmp_path / "token")
    monkeypatch.setattr(portal.shutil, "which", lambda name: None)  # no PipeWire reader: use Screenshot
    fake = FakePortal(private_bus, picture)
    try:
        Image.new("RGB", (64, 32), (200, 10, 10)).save(picture)
        backend = portal.PortalBackend(bus=Bus(private_bus), dialog_timeout=5)
        assert (backend.width, backend.height) == (64, 32) and backend.input_devices
        assert (tmp_path / "token").read_text() == "tok-1" and oct((tmp_path / "token").stat().st_mode)[-3:] == "600"
        Image.new("RGB", (64, 32), (200, 10, 10)).save(picture)
        frame = backend.capture()
        assert frame.width == 64 and frame.raw[:3] == bytes([10, 10, 200])  # BGRX
        assert not picture.exists()  # the portal's file is removed
        backend.click(10, 5)
        backend.type_text("Hi")
        backend.key_combo([backend.keysym("Control_L"), backend.keysym("s")])
        backend.sync()
        notes = [(member, body[2:]) for member, body in fake.calls if member.startswith("Notify")]
        assert notes[0] == ("NotifyPointerMotionAbsolute", [42, 10.0, 5.0])
        assert ("NotifyPointerButton", [0x110, 1]) in notes and ("NotifyPointerButton", [0x110, 0]) in notes
        keys = [body for member, body in notes if member == "NotifyKeyboardKeysym"]
        assert keys[:2] == [[0xFFE1, 1], [0xFFE1, 0]]  # one Shift tap so the app has the keymap first
        assert keys[2:6] == [[0x48, 1], [0x48, 0], [0x69, 1], [0x69, 0]]
        assert [0xFFE3, 1] in keys and [0x73, 1] in keys
        restore = [body for member, body in fake.calls if member == "SelectDevices"][0][1]
        assert restore["persist_mode"] == 2
        backend.close()
    finally:
        fake.stop()


# -- a real wlroots compositor (opt-in) --------------------------------------------------


@pytest.mark.skipif(os.environ.get("RADSIM_TEST_WAYLAND") != "1", reason="set RADSIM_TEST_WAYLAND=1 with sway --headless running")
def test_wayland_backend_on_a_real_compositor():
    from radsim.computer.wayland import WaylandBackend

    backend = WaylandBackend()
    try:
        frame = backend.capture()
        assert frame.width == backend.width > 0
        backend.move(10, 10)
        backend.sync()
        watcher = backend.open_watcher()
        assert watcher.capture().width == frame.width
        watcher.close()
    finally:
        backend.close()
