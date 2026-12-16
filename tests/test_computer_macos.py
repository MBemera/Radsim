"""The macOS backend against a fake CoreGraphics, on any OS with a C compiler.

tests/fake_macos/fake_quartz.c exports the same C functions and CF globals
that radsim/computer/macos.py calls through ctypes, so these tests check
the real ctypes calls: points passed and returned by value, UTF-16 text,
key flags, releases, the window list and the live view. They cannot check
what a real Mac does with the events; for that, run
`python -m benchmarks.computer_use.bench --backend macos --live` on a Mac.
"""

import ctypes
import ctypes.util
import os
import shutil
import stat
import struct
import subprocess
import sys
import time
from pathlib import Path

import pytest

from radsim.computer import macos
from radsim.computer.actions import parse_actions
from radsim.computer.guard import review_actions
from radsim.computer.session import ComputerSession

SOURCE = Path(__file__).parent / "fake_macos" / "fake_quartz.c"
COMPILER = shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")

pytestmark = pytest.mark.skipif(COMPILER is None or sys.platform == "darwin", reason="needs a C compiler, and not a real Mac")


class Event(ctypes.Structure):
    _fields_ = [
        ("tag", ctypes.c_int), ("type", ctypes.c_uint32), ("x", ctypes.c_double), ("y", ctypes.c_double),
        ("button", ctypes.c_uint32), ("click_state", ctypes.c_int64), ("keycode", ctypes.c_uint16),
        ("down", ctypes.c_bool), ("flags", ctypes.c_uint64), ("text", ctypes.c_uint16 * 8),
        ("text_len", ctypes.c_ulong), ("wheel1", ctypes.c_int32), ("wheel2", ctypes.c_int32),
    ]


def build(folder, name, *flags):
    path = folder / name
    subprocess.run([COMPILER, "-shared", "-fPIC", *flags, "-o", str(path), str(SOURCE)], check=True)
    return path


@pytest.fixture(scope="module")
def libs(tmp_path_factory):
    folder = tmp_path_factory.mktemp("fakequartz")
    return {"full": build(folder, "libfq.so"), "no_image": build(folder, "libfq_noimg.so", "-DNO_DISPLAY_IMAGE")}


def make(monkeypatch, path):
    monkeypatch.setattr(ctypes.util, "find_library", lambda name: str(path))
    fake = ctypes.CDLL(str(path))
    fake.fake_reset()
    fake.fake_set_image_null(0)
    fake.fake_set_image_seed(0)
    fake.fake_set_front(b"Terminal", b"zsh")
    assert fake.fake_sizeof_event() == ctypes.sizeof(Event)
    return macos.MacBackend(), fake


@pytest.fixture
def mac(monkeypatch, libs):
    return make(monkeypatch, libs["full"])


def events(fake):
    out = []
    for index in range(fake.fake_log_count()):
        event = Event()
        fake.fake_log_get(index, ctypes.byref(event))
        out.append(event)
    return out


# -- input ---------------------------------------------------------------------


def test_screen_size_is_in_points(mac):
    backend, _ = mac
    assert (backend.width, backend.height) == (4, 3)


def test_double_click_moves_then_sends_click_counts_one_and_two(mac):
    backend, fake = mac
    backend.click(2, 1, count=2)
    got = [(e.type, e.x, e.y, e.click_state) for e in events(fake)]
    assert got == [(5, 2, 1, 0), (1, 2, 1, 1), (2, 2, 1, 1), (1, 2, 1, 2), (2, 2, 1, 2)]


def test_right_click_uses_the_right_button(mac):
    backend, fake = mac
    backend.click(3, 2, button=3)
    assert [(e.type, e.button) for e in events(fake)][1:] == [(3, 1), (4, 1)]


def test_pointer_reads_back_the_last_move(mac):
    backend, fake = mac
    backend.move(3, 2)
    released = fake.fake_release_count()
    assert backend.pointer() == (3, 2)
    assert fake.fake_release_count() == released + 1  # the query event is freed


def test_typing_sends_utf16_so_any_character_works_on_any_layout(mac):
    backend, fake = mac
    backend.type_text("é€😀\n")
    got = events(fake)
    texts = [tuple(e.text[: e.text_len]) for e in got if e.text_len]
    assert texts == [(0xE9,), (0xE9,), (0x20AC,), (0x20AC,), (0xD83D, 0xDE00), (0xD83D, 0xDE00)]
    assert [(e.keycode, e.down) for e in got[-2:]] == [(36, True), (36, False)]  # Return


def test_shortcut_holds_the_command_flag_and_lets_go_in_reverse(mac):
    backend, fake = mac
    backend.key_combo(["Super_L", "c"])
    got = [(e.keycode, e.down, e.flags) for e in events(fake)]
    assert got == [(55, True, 0x100000), (8, True, 0x100000), (8, False, 0x100000), (55, False, 0x100000)]


def test_unknown_key_is_refused_before_anything_is_sent(mac):
    backend, fake = mac
    with pytest.raises(ValueError):
        backend.key_combo(["Control_L", "NoSuchKey"])
    assert fake.fake_log_count() == 0


def test_scroll_down_is_a_negative_wheel(mac):
    backend, fake = mac
    backend.scroll(1, 1, dy=3)
    assert events(fake)[-1].wheel1 == -3


def test_held_key_check_reads_the_hardware_state(mac):
    backend, fake = mac
    assert not backend.keys_down(["Escape"])
    fake.fake_hold(53, 1)
    assert backend.keys_down(["Escape"])


def test_close_lets_go_of_held_modifiers_and_stops_capture(mac):
    backend, fake = mac
    fake.fake_hold(56, 1)  # Shift
    backend.close()
    assert [(e.keycode, e.down) for e in events(fake)] == [(56, False)]
    with pytest.raises(RuntimeError):
        backend.capture()
    backend.close()  # twice is fine


# -- seeing --------------------------------------------------------------------


def test_capture_returns_retina_pixels_and_frees_everything(mac):
    backend, fake = mac
    frame = backend.capture()
    assert (frame.width, frame.height, frame.pixel_format) == (8, 6, "BGRX")
    assert frame.raw[:4] == bytes([0, 0x22, 0x33, 0]) and frame.raw[4] == 1
    assert fake.fake_release_count() == 2  # the image and its data


def test_capture_has_no_damage_events(mac):
    backend, _ = mac
    with pytest.raises(ValueError):
        backend.capture(wait_for_damage=True)
    assert backend.watch_by_damage is False and backend.capture_has_cursor is False


def bmp(width, height, pixels_bgrx, top_down=False, bitfields=False):
    rows = [pixels_bgrx[r * width * 4:(r + 1) * width * 4] for r in range(height)]
    if not top_down:
        rows.reverse()
    body = b"".join(rows)
    if bitfields:
        header = struct.pack("<IiiHHIIiiII", 108, width, -height if top_down else height, 1, 32, 3, len(body), 2835, 2835, 0, 0)
        header += struct.pack("<IIII", 0x00FF0000, 0x0000FF00, 0x000000FF, 0xFF000000) + bytes(108 - 56)
    else:
        header = struct.pack("<IiiHHIIiiII", 40, width, -height if top_down else height, 1, 32, 0, len(body), 2835, 2835, 0, 0)
    offset = 14 + len(header)
    return b"BM" + struct.pack("<IHHI", offset + len(body), 0, 0, offset) + header + body


PIXELS = bytes(range(2 * 3 * 4))


@pytest.mark.parametrize("top_down", [False, True])
@pytest.mark.parametrize("bitfields", [False, True])
def test_bmp_reader_handles_both_row_orders_and_header_kinds(top_down, bitfields):
    frame = macos.read_bmp(bmp(2, 3, PIXELS, top_down, bitfields))
    assert (frame.width, frame.height, frame.pixel_format) == (2, 3, "BGRX")
    assert frame.raw == PIXELS


def test_bmp_reader_says_no_to_other_formats():
    assert macos.read_bmp(b"not a bmp") is None
    data = bytearray(bmp(2, 3, PIXELS))
    data[28] = 24  # 24-bit
    assert macos.read_bmp(bytes(data)) is None


def test_bmp_reader_matches_pillow_when_present(tmp_path):
    image = pytest.importorskip("PIL.Image")
    picture = image.new("RGBA", (3, 2))
    picture.putdata([(10, 20, 30, 255), (40, 50, 60, 255), (70, 80, 90, 255), (1, 2, 3, 255), (4, 5, 6, 255), (7, 8, 9, 255)])
    picture.save(tmp_path / "p.bmp")
    frame = macos.read_bmp((tmp_path / "p.bmp").read_bytes())
    assert frame is not None and frame.width == 3 and frame.height == 2
    first = frame.raw[0:4]
    red, blue = (first[2], first[0]) if frame.pixel_format == "BGRX" else (first[0], first[2])
    assert (red, first[1], blue) == (10, 20, 30)


def fake_screencapture(folder, monkeypatch):
    shot = folder / "screen.bmp"
    shot.write_bytes(bmp(2, 3, PIXELS))
    tool = folder / "screencapture"
    tool.write_text(f"#!/bin/sh\nfor last; do :; done\ncp {shot} \"$last\"\n")
    tool.chmod(tool.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")


def test_when_coregraphics_gives_no_image_the_tool_takes_over_for_good(mac, tmp_path, monkeypatch):
    backend, fake = mac
    fake_screencapture(tmp_path, monkeypatch)
    fake.fake_set_image_null(1)
    assert backend.capture().raw == PIXELS
    fake.fake_set_image_null(0)
    assert backend.capture().raw == PIXELS  # stays on the tool


def test_without_cgdisplaycreateimage_the_backend_still_starts_and_sees(monkeypatch, libs, tmp_path):
    fake_screencapture(tmp_path, monkeypatch)
    backend, _ = make(monkeypatch, libs["no_image"])
    assert backend._use_screencapture is True
    assert backend.capture().raw == PIXELS


# -- the guard's front window --------------------------------------------------


def test_front_window_skips_the_menu_bar_and_names_title_and_app(mac):
    backend, _ = mac
    assert backend.active_window_title() == "zsh - Terminal"


def test_guard_blocks_control_of_a_password_manager_found_through_the_window_list(mac):
    backend, fake = mac
    fake.fake_set_front(b"1Password", b"")
    title = backend.active_window_title()
    assert title == "1Password"
    review = review_actions(parse_actions([{"action": "type", "text": "x"}]), title)
    assert "password manager" in str(review)


def test_front_window_is_fast(mac):
    backend, _ = mac
    start = time.perf_counter()
    for _ in range(200):
        backend.active_window_title()
    assert (time.perf_counter() - start) / 200 < 0.005


# -- live view and a whole session ----------------------------------------------


def test_live_view_sees_a_change_on_the_mac_backend(mac, tmp_path):
    backend, fake = mac
    session = ComputerSession(backend, audit_path=tmp_path / "a.jsonl", stop_file=tmp_path / "stop")
    try:
        assert session.start_live_view()
        first = session.view.latest()
        fake.fake_set_image_seed(9)
        frame, changed = session.view.wait_change(first, timeout=2.0)
        assert changed and frame.raw[0] == 9
    finally:
        session.close()


def test_a_session_click_lands_in_points_on_a_retina_screen(mac, tmp_path):
    backend, fake = mac
    session = ComputerSession(backend, audit_path=tmp_path / "a.jsonl", stop_file=tmp_path / "stop")
    try:
        first = session.run({})
        # The model sees the full Retina pixels (8x6); input is in points (4x3).
        assert first["timings"]["image_size"] == [8, 6], first["timings"]
        fake.fake_reset()
        result = session.run({"actions": [{"action": "click", "x": 4, "y": 2}]})
        assert result.get("success", True) is not False, result
        clicks = [(e.type, e.x, e.y) for e in events(fake) if e.type in (1, 2)]
        assert clicks == [(1, 2, 1), (2, 2, 1)]
    finally:
        session.close()
