"""Wayland backend for Hyprland (Omarchy) and other wlroots compositors.

It talks to the compositor directly with RadSim's own Wayland client
(wire.py), so it needs no root, no /dev/uinput, no ydotool daemon and
no Python packages:

- capture: zwlr_screencopy_manager_v1 into shared memory we own
- pointer: zwlr_virtual_pointer_manager_v1 (absolute moves on one output)
- keys and text: zwp_virtual_keyboard_manager_v1 with a keymap RadSim
  writes on the fly, so any character (é, €, 日本語) can be typed
- window title, pointer position, focused monitor: Hyprland IPC
  (or Sway IPC), read straight from the compositor's socket

Coordinates are pixels of the captured frame, so HiDPI scaling works:
the virtual pointer maps a fraction of the output, not points.

Hyprland 0.49+ has an optional permission system. If
`ecosystem:enforce_permissions` is on, allow RadSim's Python for
screencopy and keyboard, or the compositor will refuse it.
"""

import mmap
import os
import re
import time

from .compositor_ipc import CompositorInfo
from .frames import Frame
from .wire import Connection, WaylandError

WL_SHM_FORMAT_ARGB8888 = 0
WL_SHM_FORMAT_XRGB8888 = 1
WL_SHM_FORMAT_XBGR8888 = 0x34324258
WL_SHM_FORMAT_ABGR8888 = 0x34324241
BGRX_FORMATS = {WL_SHM_FORMAT_ARGB8888, WL_SHM_FORMAT_XRGB8888}
RGBX_FORMATS = {WL_SHM_FORMAT_XBGR8888, WL_SHM_FORMAT_ABGR8888}
Y_INVERT = 1

BUTTONS = {1: 0x110, 2: 0x112, 3: 0x111}  # BTN_LEFT, BTN_MIDDLE, BTN_RIGHT
MODIFIER_MASKS = {
    "Shift_L": 1, "Shift_R": 1, "Caps_Lock": 2, "Control_L": 4, "Control_R": 4,
    "Alt_L": 8, "Alt_R": 8, "Meta_L": 8, "Meta_R": 8, "Super_L": 64, "Super_R": 64, "ISO_Level3_Shift": 128,
}
MODIFIER_MAP_NAME = {1: "Shift", 2: "Lock", 4: "Control", 8: "Mod1", 64: "Mod4", 128: "Mod5"}
BASE_KEYS = (
    list(MODIFIER_MASKS)
    + ["Return", "Tab", "Escape", "BackSpace", "Delete", "Insert", "space", "Home", "End", "Prior", "Next",
       "Up", "Down", "Left", "Right", "Print", "Menu"]
    + [f"F{n}" for n in range(1, 13)]
    + list("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")
)
# Every printable ASCII character has its own key in the base keymap, so
# plain text never needs a keymap change. That matters: an X11 app under
# Xwayland recompiles the keymap on every change (about 30-40 ms).
ASCII_NAMES = {
    " ": "space", "-": "minus", "=": "equal", ",": "comma", ".": "period", "/": "slash", ";": "semicolon",
    "'": "apostrophe", "[": "bracketleft", "]": "bracketright", "\\": "backslash", "`": "grave",
    "!": "exclam", "@": "at", "#": "numbersign", "$": "dollar", "%": "percent", "^": "asciicircum",
    "&": "ampersand", "*": "asterisk", "(": "parenleft", ")": "parenright", "_": "underscore", "+": "plus",
    "{": "braceleft", "}": "braceright", "|": "bar", ":": "colon", '"': "quotedbl", "<": "less",
    ">": "greater", "?": "question", "~": "asciitilde",
}
BASE_KEYS += [name for name in ASCII_NAMES.values() if name not in BASE_KEYS]
FIRST_KEYCODE, LAST_KEYCODE = 9, 255  # xkb codes; Wayland sends code - 8
NAME_RE = re.compile(r"^(0x[0-9a-fA-F]{1,8}|[A-Za-z0-9_]{1,40})$")


def char_keysym(char):
    """The keysym for one character, as xkb keymap text."""
    code = ord(char)
    if char == "\n":
        return "Return"
    if char == "\t":
        return "Tab"
    if char in ASCII_NAMES:
        return ASCII_NAMES[char]
    if char.isascii() and char.isalnum():
        return char
    if 0x20 <= code <= 0x7E or 0xA0 <= code <= 0xFF:
        return f"0x{code:x}"  # Latin-1 keysyms equal the code point
    return f"0x{0x01000000 | code:x}"


def keymap_text(slots):
    """xkb keymap text for {keycode: keysym}."""
    keycodes = "\n".join(f"    <K{code}> = {code};" for code in sorted(slots))
    symbols = "\n".join(f"    key <K{code}> {{[ {sym} ]}};" for code, sym in sorted(slots.items()))
    mods = {}
    for code, sym in slots.items():
        mask = MODIFIER_MASKS.get(sym)
        if mask:
            mods.setdefault(MODIFIER_MAP_NAME[mask], []).append(f"<K{code}>")
    modmap = "\n".join(f"    modifier_map {name} {{ {', '.join(keys)} }};" for name, keys in mods.items())
    return (
        "xkb_keymap {\n"
        f'xkb_keycodes "radsim" {{\n    minimum = {FIRST_KEYCODE - 1};\n    maximum = {LAST_KEYCODE};\n{keycodes}\n}};\n'
        'xkb_types "radsim" { include "complete" };\n'
        'xkb_compatibility "radsim" { include "complete" };\n'
        f'xkb_symbols "radsim" {{\n{symbols}\n{modmap}\n}};\n'
        "};\n"
    )


def _memfd(name, data):
    fd = os.memfd_create(name, os.MFD_CLOEXEC)
    os.write(fd, data)
    return fd


def _now_ms():
    return int(time.monotonic() * 1000) & 0xFFFFFFFF


class WaylandBackend:
    name = "wayland"

    def __init__(self, output_name=None, input_devices=True):
        self.conn = conn = Connection()
        needed = ["wl_shm", "wl_seat", "wl_output", "zwlr_screencopy_manager_v1"]
        if input_devices:
            needed += ["zwlr_virtual_pointer_manager_v1", "zwp_virtual_keyboard_manager_v1"]
        missing = [interface for interface in needed if interface not in conn.globals]
        if missing:
            conn.close()
            raise WaylandError(
                "This Wayland compositor does not offer " + ", ".join(missing)
                + ". Hyprland (Omarchy) and Sway do; GNOME and KDE do not."
            )
        self.info = CompositorInfo()
        self.shm, _ = conn.bind("wl_shm", 1)
        self.seat, _ = conn.bind("wl_seat", 1)

        self.outputs = {}
        for global_name, _version in conn.globals["wl_output"]:
            object_id, version = conn.bind("wl_output", 4, name=global_name)
            record = {"id": object_id, "name": None, "scale": 1, "size": None}
            self.outputs[object_id] = record
            conn.handlers[object_id] = self._output_handler(record)
        conn.roundtrip()
        wanted = output_name or os.environ.get("RADSIM_COMPUTER_OUTPUT") or self.info.focused_output()
        chosen = next((o for o in self.outputs.values() if wanted and o["name"] == wanted), None)
        self.output = chosen or next(iter(self.outputs.values()))

        self.screencopy, self.screencopy_version = conn.bind("zwlr_screencopy_manager_v1", 3)
        self.input_devices = input_devices
        self._buffer = None  # (format, width, height, stride, buffer id, mmap)
        self._modifiers = 0
        self._last_pos = (0, 0)
        if not input_devices:
            # A watcher: screen only. RadSim's live view uses one on its
            # own connection so watching never blocks acting.
            conn.roundtrip()
            frame = self.capture()
            self.width, self.height = frame.width, frame.height
            self.live_pointer = False
            return
        manager, pointer_version = conn.bind("zwlr_virtual_pointer_manager_v1", 2)
        self.vpointer = conn.new("zwlr_virtual_pointer_v1")
        if pointer_version >= 2:
            conn.send(manager, "zwlr_virtual_pointer_manager_v1", "create_virtual_pointer_with_output", "oon",
                      self.seat, self.output["id"], self.vpointer)
        else:
            conn.send(manager, "zwlr_virtual_pointer_manager_v1", "create_virtual_pointer", "on", self.seat, self.vpointer)
        self.pointer_whole_layout = pointer_version < 2
        keyboard_manager, _ = conn.bind("zwp_virtual_keyboard_manager_v1", 1)
        self.vkeyboard = conn.new("zwp_virtual_keyboard_v1")
        conn.send(keyboard_manager, "zwp_virtual_keyboard_manager_v1", "create_virtual_keyboard", "on", self.seat, self.vkeyboard)

        self._slots = {}  # keycode -> keysym text
        self._codes = {}  # keysym text -> keycode
        self._keymap_dirty = True
        self._ensure_keys(BASE_KEYS)
        conn.roundtrip()

        frame = self.capture()
        self.width, self.height = frame.width, frame.height
        self.live_pointer = self.info.cursor() is not None

    def _output_handler(self, record):
        def handle(event, args):
            if event == "name":
                record["name"] = args[0]
            elif event == "scale":
                record["scale"] = args[0]
            elif event == "mode" and args[0] & 1:  # current mode
                record["size"] = (args[1], args[2])
        return handle

    # -- screen ---------------------------------------------------------------

    def _shm_buffer(self, fmt, width, height, stride):
        if self._buffer and self._buffer[:4] == (fmt, width, height, stride):
            return self._buffer
        if self._buffer:
            self.conn.send(self._buffer[4], "wl_buffer", "destroy")
            self._buffer[5].close()
        size = stride * height
        fd = os.memfd_create("radsim-screen", os.MFD_CLOEXEC)
        os.ftruncate(fd, size)
        memory = mmap.mmap(fd, size)
        pool = self.conn.new("wl_shm_pool")
        self.conn.send(self.shm, "wl_shm", "create_pool", "nhi", pool, fd, size)
        buffer = self.conn.new("wl_buffer")
        self.conn.send(pool, "wl_shm_pool", "create_buffer", "niiiiu", buffer, 0, width, height, stride, fmt)
        self.conn.send(pool, "wl_shm_pool", "destroy")
        os.close(fd)
        self._buffer = (fmt, width, height, stride, buffer, memory)
        return self._buffer

    def capture(self, wait_for_damage=False, timeout=2.0):
        """Copy the output. With wait_for_damage, return (frame, damage)
        only once something on screen changes, or None after timeout."""
        conn = self.conn
        frame_id = conn.new("zwlr_screencopy_frame_v1")
        state = {"buffers": [], "damage": [], "flags": 0}

        def handle(event, args):
            if event == "buffer":
                state["buffers"].append(tuple(args))
            elif event in ("buffer_done", "ready", "failed"):
                state[event] = True
            elif event == "flags":
                state["flags"] = args[0]
            elif event == "damage":
                x, y, w, h = args
                state["damage"].append((x, y, x + w, y + h))

        conn.handlers[frame_id] = handle
        conn.send(self.screencopy, "zwlr_screencopy_manager_v1", "capture_output", "nio", frame_id, 0, self.output["id"])
        try:
            got = conn.wait_for(
                lambda: state.get("failed") or (state["buffers"] and (self.screencopy_version < 3 or state.get("buffer_done"))),
                timeout,
            )
            if not got or state.get("failed"):
                raise WaylandError("The compositor would not share the screen (screencopy failed)")
            usable = [b for b in state["buffers"] if b[0] in BGRX_FORMATS | RGBX_FORMATS] or state["buffers"]
            fmt, width, height, stride = usable[0]
            buffer = self._shm_buffer(fmt, width, height, stride)
            conn.send(frame_id, "zwlr_screencopy_frame_v1", "copy_with_damage" if wait_for_damage else "copy", "o", buffer[4])
            if not conn.wait_for(lambda: state.get("ready") or state.get("failed"), timeout):
                if wait_for_damage:
                    return None
                raise WaylandError("The compositor did not finish copying the screen")
            if state.get("failed"):
                raise WaylandError("The compositor would not share the screen (screencopy failed)")
            raw = buffer[5][: stride * height]
            if state["flags"] & Y_INVERT:
                raw = b"".join(raw[row * stride : (row + 1) * stride] for row in range(height - 1, -1, -1))
            pixel_format = "BGRX" if fmt in BGRX_FORMATS else "RGBX"
            frame = Frame(width, height, raw, stride, pixel_format)
            return (frame, state["damage"]) if wait_for_damage else frame
        finally:
            conn.send(frame_id, "zwlr_screencopy_frame_v1", "destroy")
            conn.handlers.pop(frame_id, None)

    # -- pointer ----------------------------------------------------------------

    def _pointer_frame(self):
        self.conn.send(self.vpointer, "zwlr_virtual_pointer_v1", "frame")

    def move(self, x, y):
        x = max(0, min(self.width - 1, int(x)))
        y = max(0, min(self.height - 1, int(y)))
        self.conn.send(self.vpointer, "zwlr_virtual_pointer_v1", "motion_absolute", "uuuuu", _now_ms(), x, y, self.width, self.height)
        self._pointer_frame()
        self._last_pos = (x, y)

    def button(self, number, press):
        self.conn.send(self.vpointer, "zwlr_virtual_pointer_v1", "button", "uuu", _now_ms(), BUTTONS.get(number, 0x110), 1 if press else 0)
        self._pointer_frame()

    def click(self, x, y, button=1, count=1):
        self.move(x, y)
        for _ in range(count):
            self.button(button, True)
            self.button(button, False)

    def scroll(self, x, y, dx=0, dy=0):
        self.move(x, y)
        for axis, steps in ((0, dy), (1, dx)):
            if steps:
                self.conn.send(self.vpointer, "zwlr_virtual_pointer_v1", "axis_source", "u", 0)
                self.conn.send(self.vpointer, "zwlr_virtual_pointer_v1", "axis_discrete", "uufi", _now_ms(), axis, 15.0 * steps, steps)
                self._pointer_frame()

    def layout_to_input(self, x, y):
        """Compositor layout coordinates (what window positions use) to
        this backend's pixels. Differs with scaling or a second monitor."""
        layout = self.info.output_layout(self.output["name"])
        if not layout:
            return int(x), int(y)
        ox, oy, lw, lh = layout
        return round((x - ox) * self.width / lw), round((y - oy) * self.height / lh)

    def pointer(self):
        cursor = self.info.cursor()
        if cursor is None:
            return self._last_pos
        layout = self.info.output_layout(self.output["name"])
        if not layout:
            return self._last_pos
        ox, oy, lw, lh = layout
        return round((cursor[0] - ox) * self.width / lw), round((cursor[1] - oy) * self.height / lh)

    # -- keyboard ----------------------------------------------------------------

    def keysym(self, name):
        if not NAME_RE.match(name):
            raise ValueError(f"Not a key name: {name!r}")
        return name

    def _ensure_keys(self, syms, keep=()):
        """Give every keysym a keycode; rewrite the keymap only if needed."""
        missing = [sym for sym in dict.fromkeys(syms) if sym not in self._codes]
        if not missing:
            return
        free = [code for code in range(FIRST_KEYCODE, LAST_KEYCODE + 1) if code not in self._slots]
        protected = set(keep) | set(syms) | set(MODIFIER_MASKS)
        if len(free) < len(missing):
            for code, sym in list(self._slots.items()):
                if sym not in protected:
                    del self._slots[code]
                    del self._codes[sym]
                    free.append(code)
                if len(free) >= len(missing):
                    break
        if len(free) < len(missing):
            raise ValueError("Too many different characters in one step; split the text")
        for sym, code in zip(missing, sorted(free)):
            self._slots[code] = sym
            self._codes[sym] = code
        self._keymap_dirty = True

    def _upload_keymap(self):
        if not self._keymap_dirty:
            return
        data = keymap_text(self._slots).encode() + b"\0"
        fd = _memfd("radsim-keymap", data)
        try:
            self.conn.send(self.vkeyboard, "zwp_virtual_keyboard_v1", "keymap", "uhu", 1, fd, len(data))
        finally:
            os.close(fd)
        self._keymap_dirty = False

    def _key(self, sym, press):
        self.conn.send(self.vkeyboard, "zwp_virtual_keyboard_v1", "key", "uuu", _now_ms(), self._codes[sym] - 8, 1 if press else 0)

    def _set_modifiers(self, mask):
        self._modifiers = mask
        self.conn.send(self.vkeyboard, "zwp_virtual_keyboard_v1", "modifiers", "uuuu", mask, 0, 0, 0)

    def key_combo(self, names):
        self._ensure_keys(names)
        self._upload_keymap()
        mask = 0
        for name in names:
            self._key(name, True)
            if name in MODIFIER_MASKS:
                mask |= MODIFIER_MASKS[name]
                self._set_modifiers(mask)
        for name in reversed(names):
            self._key(name, False)
            if name in MODIFIER_MASKS:
                mask &= ~MODIFIER_MASKS[name]
                self._set_modifiers(mask)

    def type_text(self, text):
        syms = [char_keysym(char) for char in text]
        chunk_limit = (LAST_KEYCODE - FIRST_KEYCODE + 1) - len(MODIFIER_MASKS) - 8
        start = 0
        while start < len(syms):
            unique, end = set(), start
            while end < len(syms) and (syms[end] in unique or len(unique) < chunk_limit):
                unique.add(syms[end])
                end += 1
            self._ensure_keys(syms[start:end])
            self._upload_keymap()
            if self._modifiers:
                self._set_modifiers(0)
            for sym in syms[start:end]:
                self._key(sym, True)
                self._key(sym, False)
            start = end

    def prepare_text(self, text):
        """Load the keys for text into the keymap now, before the batch
        starts, so the app's keymap reload overlaps the earlier actions."""
        syms = [char_keysym(char) for char in text]
        if len(set(syms) - set(self._codes)) <= (LAST_KEYCODE - FIRST_KEYCODE + 1) - len(BASE_KEYS):
            self._ensure_keys(syms)
            self._upload_keymap()

    def keys_down(self, names):
        return False  # Wayland gives no global key state; use the stop file or a Hyprland bind.

    # -- context ----------------------------------------------------------------

    def active_window_title(self):
        window = self.info.active_window()
        title, app = window.get("title", ""), window.get("class", "")
        return f"{title} | {app}" if app else title

    def sync(self):
        self.conn.roundtrip()

    def open_watcher(self):
        """A second, screen-only connection for the live view."""
        return WaylandBackend(self.output["name"], input_devices=False)

    watch_by_damage = True  # the compositor tells us what changed
    # Software cursors (headless outputs, some GPUs) end up in captures even
    # with overlay_cursor off, so the session ignores the pointer's spot.
    capture_has_cursor = True

    def close(self):
        try:
            if self.input_devices:
                if self._modifiers:
                    self._set_modifiers(0)
                self.conn.send(self.vpointer, "zwlr_virtual_pointer_v1", "destroy")
                self.conn.send(self.vkeyboard, "zwp_virtual_keyboard_v1", "destroy")
            self.conn.roundtrip(timeout=1)
        except (OSError, WaylandError):
            pass
        if self._buffer:
            self._buffer[5].close()
        self.conn.close()
