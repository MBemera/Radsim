"""Desktop portal backend (GNOME, KDE): input order, paste, first-use warm-up.

These tests use a fake D-Bus connection, so they need no desktop. The fixes
they cover were found on a real headless GNOME Shell 46.
"""

import os
import threading
import time
from types import SimpleNamespace

import pytest

from radsim.computer import portal
from radsim.computer.frames import Frame
from radsim.computer.session import MODES, ComputerSession


class FakeBus:
    """Records every portal call. Clipboard writes go to a pipe we read back."""

    def __init__(self, transfers=()):
        self.calls = []
        self.transfers = list(transfers)
        self.written = []

    def call(self, destination, path, interface, member, signature="", args=(), timeout=10.0):
        self.calls.append((member, args))
        if member == "SelectionWrite":
            read_end, write_end = os.pipe()
            self._read_end = read_end
            return (write_end,)
        if member == "SelectionWriteDone":
            self.written.append(os.read(self._read_end, 1000).decode("utf-8"))
            os.close(self._read_end)
        return ()

    def send(self, *args, **kwargs):
        self.calls.append(("send", args))

    def close(self):
        pass

    def wait_signal(self, test, timeout):
        while self.transfers:
            message = self.transfers.pop(0)
            if test(message):
                return message
        return None

    def keys(self):
        """(keysym, pressed) for every key event sent, in order."""
        return [(args[2], args[3]) for member, args in self.calls if member == "NotifyKeyboardKeysym"]


def make_backend(bus=None, clipboard=False):
    backend = object.__new__(portal.PortalBackend)
    backend.bus = bus or FakeBus()
    backend.session = "/session/1"
    backend.stream = 7
    backend.input_devices = True
    backend.clipboard = clipboard
    backend._keyboard_ready = False
    backend._pointer_ready = False
    backend._held = set()
    backend._lookup = None
    backend._last_pos = (0, 0)
    backend.width, backend.height = 1920, 1080
    backend.reader = None
    backend.stream_error = None
    backend._wl_copy = None
    return backend


@pytest.fixture(autouse=True)
def no_waits(monkeypatch):
    monkeypatch.setattr(portal, "KEYMAP_SETTLE_S", 0)
    monkeypatch.setattr(portal, "POINTER_SETTLE_S", 0)


def test_split_for_layout_keeps_ascii_typed_and_the_rest_pasted():
    assert portal._split_for_layout("Hi café\n日本!") == [("Hi caf", False), ("é", True), ("\n", False), ("日本", True), ("!", False)]
    assert portal._split_for_layout("") == []


def test_every_input_event_waits_for_its_reply():
    # Sent without waiting, GNOME saw a key release before its press.
    bus = FakeBus()
    backend = make_backend(bus)
    backend.click(10, 20)
    members = [member for member, _ in bus.calls]
    assert members[-2:] == ["NotifyPointerButton", "NotifyPointerButton"]
    assert all(args[0] == "/session/1" for _, args in bus.calls)


def test_first_key_of_a_session_taps_shift_once():
    bus = FakeBus()
    backend = make_backend(bus)
    shift = backend.keysym("Shift_L")
    backend.type_text("ab")
    backend.type_text("c")
    assert bus.keys() == [(shift, 1), (shift, 0), (ord("a"), 1), (ord("a"), 0), (ord("b"), 1), (ord("b"), 0), (ord("c"), 1), (ord("c"), 0)]


def test_first_move_of_a_session_is_sent_twice_then_once():
    bus = FakeBus()
    backend = make_backend(bus)
    backend.move(5, 6)
    backend.move(7, 8)
    moves = [args[3:] for member, args in bus.calls if member == "NotifyPointerMotionAbsolute"]
    assert moves == [(5.0, 6.0), (5.0, 6.0), (7.0, 8.0)]


def test_close_releases_keys_that_are_still_held():
    bus = FakeBus()
    backend = make_backend(bus)
    backend._keyboard_ready = True
    ctrl = backend.keysym("Control_L")
    backend._key(ctrl, True)
    backend.reader = None
    backend.close()
    assert bus.keys()[-1] == (ctrl, 0)
    assert not backend._held


def test_key_combo_lets_go_of_keys_when_a_press_fails():
    bus = FakeBus()
    backend = make_backend(bus)
    backend._keyboard_ready = True
    ctrl = backend.keysym("Control_L")
    calls = {"n": 0}
    real = backend._notify

    def flaky(member, signature, *args):
        calls["n"] += 1
        if calls["n"] == 2:
            raise portal.PortalError("desktop went away")
        return real(member, signature, *args)

    backend._notify = flaky
    with pytest.raises(portal.PortalError):
        backend.key_combo([ctrl, ord("v")])
    assert (ctrl, 0) in bus.keys()
    assert not backend._held


def test_text_outside_the_layout_is_pasted_through_the_clipboard():
    transfer = SimpleNamespace(member="SelectionTransfer", body=("/session/1", "text/plain;charset=utf-8", 42))
    bus = FakeBus(transfers=[transfer])
    backend = make_backend(bus, clipboard=True)
    backend.type_text("a€b")
    members = [member for member, _ in bus.calls]
    assert "SetSelection" in members
    assert bus.written == ["€"]
    done = [args for member, args in bus.calls if member == "SelectionWriteDone"]
    assert done == [("/session/1", 42, True)]
    typed = [sym for sym, pressed in bus.keys() if pressed]
    assert ord("a") in typed and ord("b") in typed and backend.keysym("Control_L") in typed


def test_without_any_clipboard_text_outside_the_layout_fails_loudly(monkeypatch):
    # GNOME and KDE drop such keysyms without an error, so typing them would
    # lose the text silently (seen on KDE Plasma 5.27).
    monkeypatch.setattr(portal.shutil, "which", lambda name: None)
    bus = FakeBus()
    backend = make_backend(bus, clipboard=False)
    with pytest.raises(portal.PortalError, match="wl-clipboard"):
        backend.type_text("aé")
    assert (portal.char_keysym("é"), 1) not in bus.keys()


def test_without_portal_clipboard_wl_copy_pastes_and_waits_for_the_app(monkeypatch, tmp_path):
    # KDE Plasma 5 has no Clipboard portal. wl-copy serves the text; typing
    # goes on only once the app has read it, so the order stays right.
    fake = tmp_path / "wl-copy"
    fake.write_text("#!/bin/sh\nread -r x\nsleep 0.15\nprintf '\\342\\202\\254'\nsleep 5\n")
    fake.chmod(0o755)
    monkeypatch.setattr(portal.shutil, "which", lambda name: str(fake) if name == "wl-copy" else None)
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-test")
    monkeypatch.setattr(portal, "WL_COPY_SETTLE_S", 0)
    bus = FakeBus()
    backend = make_backend(bus, clipboard=False)
    started = time.monotonic()
    backend.type_text("a\u20acb")
    elapsed = time.monotonic() - started
    pressed = [sym for sym, down in bus.keys() if down]
    ctrl = backend.keysym("Control_L")
    assert pressed.index(ord("a")) < pressed.index(ctrl) < pressed.index(ord("b"))
    assert elapsed >= 0.12
    assert backend._wl_copy is not None
    backend._stop_wl_copy()
    assert backend._wl_copy is None


class FakeReader:
    """Frames arrive on a timer, like a portal stream on a slow desktop."""

    def __init__(self, frames, gap):
        self.frames = frames
        self.gap = gap
        self.gap_ms = gap * 1000
        self.seq = 1
        self.frame = frames[0]
        self.at = time.monotonic()
        self._new = threading.Condition()
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        for frame in self.frames[1:]:
            time.sleep(self.gap)
            with self._new:
                self.frame, self.seq, self.at = frame, self.seq + 1, time.monotonic()
                self._new.notify_all()

    def latest(self, after_seq=None, timeout=2.0):
        with self._new:
            self._new.wait_for(lambda: after_seq is None or self.seq > after_seq, timeout)
            return self.frame, self.seq


def blank(value):
    return Frame(4, 4, bytes([value] * 64), 16, "BGRX")


def test_a_look_waits_for_a_screen_that_is_still_changing():
    # A window that has just opened shows up empty in the first frame.
    backend = make_backend()
    backend.reader = FakeReader([blank(0), blank(1), blank(2)], gap=0.03)
    assert backend.capture().raw[0] == 2


def test_a_look_at_a_still_screen_returns_at_once():
    backend = make_backend()
    backend.reader = FakeReader([blank(9)], gap=0.03)
    backend.reader.at -= 1.0  # last change was a second ago
    start = time.monotonic()
    assert backend.capture().raw[0] == 9
    assert time.monotonic() - start < 0.01


def test_quiet_window_is_never_shorter_than_the_stream_gap():
    session = ComputerSession.__new__(ComputerSession)
    session.still_boost_ms = 0
    session.backend = SimpleNamespace(frame_gap_ms=60.0)
    assert session._still_ms(MODES["fast"]) == pytest.approx(90.0)
    session.backend = SimpleNamespace(frame_gap_ms=5.0)
    assert session._still_ms(MODES["fast"]) == MODES["fast"]["still_ms"]
    session.backend = SimpleNamespace()
    assert session._still_ms(MODES["default"]) == MODES["default"]["still_ms"]


def test_enter_waits_for_the_user_but_desktop_shortcuts_do_not():
    from radsim.computer.actions import parse_actions
    from radsim.computer.streaming import submits

    def key(keys):
        return parse_actions([{"action": "key", "keys": keys}])[0]

    assert submits(key("Return"))
    assert submits(key("ctrl+Return"))  # sends in many chat apps
    assert not submits(key("super+Return"))  # opens a terminal on Omarchy and Sway
    assert submits(parse_actions([{"action": "type", "text": "hi\n"}])[0])
