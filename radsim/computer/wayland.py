"""Wayland backend (wlroots compositors such as Hyprland and Sway).

Wayland lets no client read the screen or fake input directly, so this
backend uses the standard helper tools: grim to capture, ydotool for the
mouse and keys, wtype for text, and hyprctl for the pointer and window
title on Hyprland. It is slower than the X11 backend (each step starts
a process) but works on Omarchy and other Hyprland setups.

Needs: grim, ydotool with ydotoold running, and wtype. On Hyprland,
hyprctl gives exact pointer moves; elsewhere ydotool's absolute move is
used.

Status: written, not yet run in RadSim's test runs (the sandbox has no
Wayland compositor).
"""

import json
import os
import shutil
import subprocess

from .frames import Frame

TIMEOUT = 5
YDOTOOL_BUTTON = {1: "0xC0", 3: "0xC1", 2: "0xC2"}
# Linux input event codes for ydotool key.
KEYCODES = {
    "Return": 28, "Escape": 1, "Tab": 15, "BackSpace": 14, "Delete": 111, "space": 57,
    "Home": 102, "End": 107, "Prior": 104, "Next": 109, "Up": 103, "Down": 108, "Left": 105, "Right": 106,
    "Control_L": 29, "Shift_L": 42, "Alt_L": 56, "Super_L": 125,
    **{f"F{n}": code for n, code in zip(range(1, 11), range(59, 69))}, "F11": 87, "F12": 88,
}
_LETTERS = "qwertyuiop"
for _i, _c in enumerate(_LETTERS):
    KEYCODES[_c] = 16 + _i
for _i, _c in enumerate("asdfghjkl"):
    KEYCODES[_c] = 30 + _i
for _i, _c in enumerate("zxcvbnm"):
    KEYCODES[_c] = 44 + _i
for _i, _c in enumerate("1234567890"):
    KEYCODES[_c] = 2 + _i


def _run(args, capture=False):
    completed = subprocess.run(args, capture_output=True, timeout=TIMEOUT)
    if completed.returncode != 0:
        raise RuntimeError(f"{args[0]} failed: {completed.stderr.decode(errors='replace').strip()[:200]}")
    return completed.stdout if capture else None


class WaylandBackend:
    name = "wayland"

    def __init__(self):
        missing = [tool for tool in ("grim", "ydotool", "wtype") if not shutil.which(tool)]
        if missing:
            raise RuntimeError("Wayland computer use needs: " + ", ".join(missing))
        self._hyprland = bool(os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")) and shutil.which("hyprctl")
        frame = self.capture()
        self.width, self.height = frame.width, frame.height

    def capture(self):
        data = _run(["grim", "-t", "ppm", "-"], capture=True)
        header_end = 0
        fields = []
        while len(fields) < 4:
            start = header_end
            while data[start:start + 1].isspace():
                start += 1
            end = start
            while not data[end:end + 1].isspace():
                end += 1
            fields.append(data[start:end])
            header_end = end
        width, height = int(fields[1]), int(fields[2])
        rgb = data[header_end + 1 : header_end + 1 + width * height * 3]
        rgbx = bytearray(width * height * 4)
        rgbx[0::4] = rgb[0::3]
        rgbx[1::4] = rgb[1::3]
        rgbx[2::4] = rgb[2::3]
        return Frame(width, height, bytes(rgbx), width * 4, "RGBX")

    def move(self, x, y):
        if self._hyprland:
            _run(["hyprctl", "dispatch", "movecursor", str(int(x)), str(int(y))])
        else:
            _run(["ydotool", "mousemove", "--absolute", "-x", str(int(x)), "-y", str(int(y))])

    def button(self, number, press):
        code = int(YDOTOOL_BUTTON[number], 16) & 0x0F
        _run(["ydotool", "click", hex((0x40 if press else 0x80) | code)])

    def click(self, x, y, button=1, count=1):
        self.move(x, y)
        _run(["ydotool", "click", "--repeat", str(count), "--next-delay", "30", YDOTOOL_BUTTON[button]])

    def scroll(self, x, y, dx=0, dy=0):
        self.move(x, y)
        _run(["ydotool", "mousemove", "--wheel", "-x", str(int(dx)), "-y", str(-int(dy))])

    def keysym(self, name):
        return name

    def key_combo(self, names):
        codes = []
        for name in names:
            code = KEYCODES.get(name, KEYCODES.get(name.lower()))
            if code is None:
                raise ValueError(f"Unknown key {name!r} for ydotool")
            codes.append(code)
        sequence = [f"{code}:1" for code in codes] + [f"{code}:0" for code in reversed(codes)]
        _run(["ydotool", "key", *sequence])

    def type_text(self, text):
        _run(["wtype", "--", text])

    def sync(self):
        pass

    def pointer(self):
        if self._hyprland:
            out = _run(["hyprctl", "cursorpos"], capture=True).decode().strip()
            x, y = out.split(",")
            return int(x), int(y)
        raise RuntimeError("Pointer position needs Hyprland on Wayland")

    def active_window_title(self):
        if not self._hyprland:
            return ""
        try:
            info = json.loads(_run(["hyprctl", "activewindow", "-j"], capture=True) or b"{}")
            return f"{info.get('class', '')} {info.get('title', '')}".strip()
        except (RuntimeError, ValueError):
            return ""
