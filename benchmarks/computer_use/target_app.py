"""A tiny X11 test app with known targets, used to test computer use.

It draws coloured squares and a text box, and writes every click, key,
drag and scroll it receives to a JSON-lines log. That log is the ground
truth: a test passes only if the app really got the input the agent
meant to send. Pure ctypes, so it runs on a bare Xvfb with no toolkit.

Usage: python target_app.py --log events.jsonl [--seed 1] [--targets 12]
       [--slow-ms 0]   # delay each redraw to imitate a slow app
"""

import argparse
import ctypes
import ctypes.util
import json
import os
import random
import select
import sys
import time

X = ctypes.CDLL(ctypes.util.find_library("X11"))
X.XOpenDisplay.restype = ctypes.c_void_p
X.XOpenDisplay.argtypes = [ctypes.c_char_p]
X.XDefaultRootWindow.restype = ctypes.c_ulong
X.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
X.XDisplayWidth.argtypes = [ctypes.c_void_p, ctypes.c_int]
X.XDisplayHeight.argtypes = [ctypes.c_void_p, ctypes.c_int]
X.XCreateSimpleWindow.restype = ctypes.c_ulong
X.XCreateSimpleWindow.argtypes = [
    ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_int, ctypes.c_uint, ctypes.c_uint,
    ctypes.c_uint, ctypes.c_ulong, ctypes.c_ulong,
]
X.XSelectInput.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_long]
X.XMapRaised.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
X.XCreateGC.restype = ctypes.c_void_p
X.XCreateGC.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_void_p]
X.XSetForeground.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong]
X.XFillRectangle.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_uint, ctypes.c_uint]
X.XFlush.argtypes = [ctypes.c_void_p]
X.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
X.XPending.argtypes = [ctypes.c_void_p]
X.XNextEvent.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
X.XConnectionNumber.argtypes = [ctypes.c_void_p]
X.XSetInputFocus.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
X.XLookupString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int, ctypes.POINTER(ctypes.c_ulong), ctypes.c_void_p]
X.XRefreshKeyboardMapping.argtypes = [ctypes.c_void_p]
X.XStoreName.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_char_p]

KEY_PRESS, BUTTON_PRESS, BUTTON_RELEASE, MOTION, EXPOSE, MAPPING_NOTIFY = 2, 4, 5, 6, 12, 34
MASK = (1 << 0) | (1 << 2) | (1 << 3) | (1 << 13) | (1 << 15)  # key, button press/release, button motion, exposure

SIZE = 40
BACKGROUND = 0x303030
BOX = (0x202020, 0xF0F0F0)


def palette(count):
    """Distinct, saturated colours that never collide with the background."""
    colours = []
    for index in range(count):
        hue = index / count
        r, g, b = _hsv(hue, 0.9, 0.95)
        colours.append((int(r * 255) << 16) | (int(g * 255) << 8) | int(b * 255))
    return colours


def _hsv(h, s, v):
    i = int(h * 6) % 6
    f = h * 6 - int(h * 6)
    p, q, t = v * (1 - s), v * (1 - f * s), v * (1 - (1 - f) * s)
    return [(v, t, p), (q, v, p), (p, v, t), (p, q, v), (t, p, v), (v, p, q)][i]


def layout(width, height, count, seed):
    rng = random.Random(seed)
    targets = []
    tries = 0
    while len(targets) < count and tries < 10000:
        tries += 1
        x = rng.randint(20, width - SIZE - 20)
        y = rng.randint(20, height - 140 - SIZE)
        if all(abs(x - t[0]) > SIZE + 10 or abs(y - t[1]) > SIZE + 10 for t in targets):
            targets.append((x, y))
    return targets


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--log", required=True)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--targets", type=int, default=12)
    parser.add_argument("--slow-ms", type=int, default=0)
    parser.add_argument("--stage-gap-ms", type=int, default=0, help="paint a click in two steps this far apart")
    parser.add_argument("--busy", action="store_true", help="fill the background with text-like marks, like a real app")
    args = parser.parse_args()

    dpy = X.XOpenDisplay(None)
    if not dpy:
        sys.exit("cannot open display")
    root = X.XDefaultRootWindow(dpy)
    width, height = X.XDisplayWidth(dpy, 0), X.XDisplayHeight(dpy, 0)
    win = X.XCreateSimpleWindow(dpy, root, 0, 0, width, height, 0, 0, BACKGROUND)
    X.XStoreName(dpy, win, b"RadSim target app")
    X.XSelectInput(dpy, win, MASK)
    X.XMapRaised(dpy, win)
    gc = X.XCreateGC(dpy, win, 0, None)
    X.XSync(dpy, 0)
    X.XSetInputFocus(dpy, win, 2, 0)  # RevertToParent, CurrentTime

    positions = layout(width, height, args.targets, args.seed)
    colours = palette(len(positions))
    hit = [False] * len(positions)
    text_box = (20, height - 100, width - 40, 60)
    typed = []
    log = open(args.log, "a", buffering=1)

    def emit(record):
        record["t"] = time.monotonic()
        log.write(json.dumps(record) + "\n")

    emit({
        "type": "layout",
        "width": width,
        "height": height,
        "size": SIZE,
        "targets": [{"id": i, "x": x, "y": y, "colour": colours[i]} for i, (x, y) in enumerate(positions)],
        "text_box": text_box,
    })

    rng = random.Random(args.seed + 1000)
    marks = []
    if args.busy:
        # Lines of word-like blocks, like a page of text or a busy toolbar.
        for line_y in range(8, height - 150, 18):
            x = 8
            while x < width - 60:
                word = rng.randint(12, 70)
                marks.append((x, line_y, word, rng.choice((8, 10, 11)), rng.choice((0x9A9A9A, 0xC8C8C8, 0x6FA8DC, 0xE0E0E0))))
                x += word + rng.randint(5, 12)

    def draw():
        X.XSetForeground(dpy, gc, BACKGROUND)
        X.XFillRectangle(dpy, win, gc, 0, 0, width, height)
        for mx, my, mw, mh, colour in marks:
            if any(tx - 6 <= mx + mw and mx <= tx + SIZE + 6 and ty - 6 <= my + mh and my <= ty + SIZE + 6 for tx, ty in positions):
                continue  # keep targets on a clean patch so colours stay exact
            X.XSetForeground(dpy, gc, colour)
            X.XFillRectangle(dpy, win, gc, mx, my, mw, mh)
        now = time.monotonic()
        for i, (x, y) in enumerate(positions):
            colour = 0xFFFFFF if hit[i] else colours[i]
            if staged.get(i, 0) > now:
                colour = 0x808080  # first paint step: grey, then white
            X.XSetForeground(dpy, gc, colour)
            X.XFillRectangle(dpy, win, gc, x, y, SIZE, SIZE)
        bx, by, bw, bh = text_box
        X.XSetForeground(dpy, gc, BOX[0])
        X.XFillRectangle(dpy, win, gc, bx, by, bw, bh)
        # One small bar per typed character: a visible change for each key.
        X.XSetForeground(dpy, gc, BOX[1])
        for index in range(min(len(typed), (bw - 10) // 6)):
            X.XFillRectangle(dpy, win, gc, bx + 5 + index * 6, by + 20, 4, 20)
        X.XFlush(dpy)

    def target_at(x, y):
        for i, (tx, ty) in enumerate(positions):
            if tx <= x < tx + SIZE and ty <= y < ty + SIZE:
                return i
        return None

    staged = {}
    event = ctypes.create_string_buffer(192)
    keysym = ctypes.c_ulong()
    chars = ctypes.create_string_buffer(32)
    fd = X.XConnectionNumber(dpy)
    redraw_due = time.monotonic()
    emit({"type": "ready"})
    while True:
        while X.XPending(dpy):
            X.XNextEvent(dpy, event)
            kind = int.from_bytes(event.raw[0:4], "little")
            x = int.from_bytes(event.raw[64:68], "little", signed=True)
            y = int.from_bytes(event.raw[68:72], "little", signed=True)
            detail = int.from_bytes(event.raw[84:88], "little")
            state = int.from_bytes(event.raw[80:84], "little")
            if kind == MAPPING_NOTIFY:
                X.XRefreshKeyboardMapping(event)
                continue
            if kind == BUTTON_PRESS:
                if detail in (4, 5, 6, 7):
                    emit({"type": "scroll", "x": x, "y": y, "button": detail})
                else:
                    target = target_at(x, y)
                    if target is not None:
                        hit[target] = not hit[target]
                        if args.stage_gap_ms:
                            staged[target] = time.monotonic() + args.slow_ms / 1000 + args.stage_gap_ms / 1000
                    emit({"type": "press", "x": x, "y": y, "button": detail, "target": target})
            elif kind == BUTTON_RELEASE and detail not in (4, 5, 6, 7):
                emit({"type": "release", "x": x, "y": y, "button": detail})
            elif kind == MOTION:
                emit({"type": "drag", "x": x, "y": y})
            elif kind == KEY_PRESS:
                count = X.XLookupString(event, chars, 32, ctypes.byref(keysym), None)
                text = chars.raw[:count].decode("latin-1") if count else ""
                if keysym.value >= 0x01000000:
                    text = chr(keysym.value & 0xFFFFFF)
                elif 0x20 <= keysym.value <= 0xFF:
                    text = chr(keysym.value)
                emit({"type": "key", "keysym": keysym.value, "text": text, "state": state})
                if text and (text.isprintable() or text == " "):
                    typed.append(text)
                elif keysym.value == 0xFF08 and typed:
                    typed.pop()
            if kind in (BUTTON_PRESS, KEY_PRESS, EXPOSE):
                redraw_due = time.monotonic() + args.slow_ms / 1000
        now = time.monotonic()
        if redraw_due is not None and now >= redraw_due:
            draw()
            redraw_due = None
            pending = [t for t in staged.values() if t > now]
            if pending:
                redraw_due = min(pending)
        timeout = 0.05 if redraw_due is None else max(0.0, redraw_due - now)
        select.select([fd], [], [], timeout)


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUNBUFFERED", "1")
    main()
