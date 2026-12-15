"""X11 backend for computer use: input with XTest, capture with XShm.

Talks to libX11, libXtst and libXext through ctypes, so it needs no
Python packages. One action is a few microseconds of C calls, and one
full-screen capture with MIT-SHM is a few milliseconds. This is the
reason the backend does not shell out to xdotool or ImageMagick.

On Wayland desktops (Hyprland, GNOME, KDE), this backend can only see
and control XWayland windows. Use the Wayland backend there.
"""

import ctypes
import ctypes.util
import os
import threading
import time

from .frames import Frame

# --- ctypes bindings -------------------------------------------------------

_c_ulong_p = ctypes.POINTER(ctypes.c_ulong)
ZPIXMAP = 2
ALL_PLANES = 0xFFFFFFFF
IPC_PRIVATE = 0
IPC_CREAT = 0o1000
IPC_RMID = 0
NO_SYMBOL = 0
BIND_SETTLE_SECONDS = 0.03


class _XImage(ctypes.Structure):
    """Leading fields of the Xlib XImage struct (enough to read pixels)."""

    _fields_ = [
        ("width", ctypes.c_int),
        ("height", ctypes.c_int),
        ("xoffset", ctypes.c_int),
        ("format", ctypes.c_int),
        ("data", ctypes.c_void_p),
        ("byte_order", ctypes.c_int),
        ("bitmap_unit", ctypes.c_int),
        ("bitmap_bit_order", ctypes.c_int),
        ("bitmap_pad", ctypes.c_int),
        ("depth", ctypes.c_int),
        ("bytes_per_line", ctypes.c_int),
        ("bits_per_pixel", ctypes.c_int),
        ("red_mask", ctypes.c_ulong),
        ("green_mask", ctypes.c_ulong),
        ("blue_mask", ctypes.c_ulong),
        ("obdata", ctypes.c_void_p),
        # The function table follows; we only call XDestroyImage via Xlib.
        ("f", ctypes.c_void_p * 6),
    ]


class _XShmSegmentInfo(ctypes.Structure):
    _fields_ = [
        ("shmseg", ctypes.c_ulong),
        ("shmid", ctypes.c_int),
        ("shmaddr", ctypes.c_void_p),
        ("readOnly", ctypes.c_int),
    ]


def _load(name):
    path = ctypes.util.find_library(name)
    if not path:
        raise OSError(f"lib{name} not found")
    return ctypes.CDLL(path)


class X11Unavailable(RuntimeError):
    """Raised when no X display can be opened."""


class X11Backend:
    """Drive one X display: move, click, type, scroll and capture."""

    name = "x11"

    def __init__(self, display_name=None):
        try:
            self._x = _load("X11")
            self._xtst = _load("Xtst")
        except OSError as error:
            raise X11Unavailable(str(error)) from error
        try:
            self._xext = _load("Xext")
        except OSError:
            self._xext = None
        self._libc = ctypes.CDLL(None, use_errno=True)
        self._declare()

        target = display_name or os.environ.get("RADSIM_COMPUTER_DISPLAY") or os.environ.get("DISPLAY")
        if not target:
            raise X11Unavailable("No X display (DISPLAY is not set)")
        self.display_name = target
        self._dpy = self._x.XOpenDisplay(target.encode())
        if not self._dpy:
            raise X11Unavailable(f"Cannot open X display {target}")
        self._lock = threading.Lock()
        self._root = self._x.XDefaultRootWindow(self._dpy)
        self.width = self._x.XDisplayWidth(self._dpy, 0)
        self.height = self._x.XDisplayHeight(self._dpy, 0)
        self._keymap = {}
        self._spare_keycodes = []
        self._bound = {}  # keysym -> spare keycode, oldest first
        self._load_keymap()
        self._shm = None
        self._shm_image = None
        self._init_shm()
        self._last_pointer = None

    # -- setup ---------------------------------------------------------------

    def _declare(self):
        x = self._x
        x.XOpenDisplay.restype = ctypes.c_void_p
        x.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x.XDefaultRootWindow.restype = ctypes.c_ulong
        x.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        x.XDisplayWidth.argtypes = [ctypes.c_void_p, ctypes.c_int]
        x.XDisplayHeight.argtypes = [ctypes.c_void_p, ctypes.c_int]
        x.XFlush.argtypes = [ctypes.c_void_p]
        x.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
        x.XCloseDisplay.argtypes = [ctypes.c_void_p]
        x.XStringToKeysym.restype = ctypes.c_ulong
        x.XStringToKeysym.argtypes = [ctypes.c_char_p]
        x.XKeysymToKeycode.restype = ctypes.c_ubyte
        x.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        x.XDisplayKeycodes.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int)]
        x.XGetKeyboardMapping.restype = _c_ulong_p
        x.XGetKeyboardMapping.argtypes = [ctypes.c_void_p, ctypes.c_ubyte, ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
        x.XChangeKeyboardMapping.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, _c_ulong_p, ctypes.c_int]
        x.XFree.argtypes = [ctypes.c_void_p]
        x.XGetImage.restype = ctypes.POINTER(_XImage)
        x.XGetImage.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_int,
            ctypes.c_uint, ctypes.c_uint, ctypes.c_ulong, ctypes.c_int,
        ]
        x.XQueryPointer.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong,
            ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_uint),
        ]
        x.XGetInputFocus.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_int)]
        x.XQueryKeymap.argtypes = [ctypes.c_void_p, ctypes.c_char * 32]
        x.XDefaultVisual.restype = ctypes.c_void_p
        x.XDefaultVisual.argtypes = [ctypes.c_void_p, ctypes.c_int]
        x.XDefaultDepth.argtypes = [ctypes.c_void_p, ctypes.c_int]
        x.XInternAtom.restype = ctypes.c_ulong
        x.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
        x.XGetWindowProperty.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_long, ctypes.c_long,
            ctypes.c_int, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_void_p),
        ]

        t = self._xtst
        t.XTestFakeMotionEvent.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_ulong]
        t.XTestFakeButtonEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
        t.XTestFakeKeyEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]

        libc = self._libc
        libc.shmget.argtypes = [ctypes.c_int, ctypes.c_size_t, ctypes.c_int]
        libc.shmat.restype = ctypes.c_void_p
        libc.shmat.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_int]
        libc.shmdt.argtypes = [ctypes.c_void_p]
        libc.shmctl.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]

    def _init_shm(self):
        """Set up a shared-memory image for fast captures. Falls back quietly."""
        if self._xext is None or os.environ.get("RADSIM_COMPUTER_NO_SHM"):
            return
        e = self._xext
        try:
            e.XShmQueryExtension.argtypes = [ctypes.c_void_p]
            if not e.XShmQueryExtension(self._dpy):
                return
            e.XShmCreateImage.restype = ctypes.POINTER(_XImage)
            e.XShmCreateImage.argtypes = [
                ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint, ctypes.c_int,
                ctypes.c_char_p, ctypes.POINTER(_XShmSegmentInfo), ctypes.c_uint, ctypes.c_uint,
            ]
            e.XShmAttach.argtypes = [ctypes.c_void_p, ctypes.POINTER(_XShmSegmentInfo)]
            e.XShmDetach.argtypes = [ctypes.c_void_p, ctypes.POINTER(_XShmSegmentInfo)]
            e.XShmGetImage.argtypes = [
                ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(_XImage),
                ctypes.c_int, ctypes.c_int, ctypes.c_ulong,
            ]
            info = _XShmSegmentInfo()
            visual = self._x.XDefaultVisual(self._dpy, 0)
            depth = self._x.XDefaultDepth(self._dpy, 0)
            image = e.XShmCreateImage(self._dpy, visual, depth, ZPIXMAP, None, ctypes.byref(info), self.width, self.height)
            if not image or image.contents.bits_per_pixel != 32:
                return
            size = image.contents.bytes_per_line * image.contents.height
            shmid = self._libc.shmget(IPC_PRIVATE, size, IPC_CREAT | 0o600)
            if shmid < 0:
                return
            addr = self._libc.shmat(shmid, None, 0)
            if addr in (None, ctypes.c_void_p(-1).value):
                self._libc.shmctl(shmid, IPC_RMID, None)
                return
            info.shmid = shmid
            info.shmaddr = addr
            info.readOnly = 0
            image.contents.data = addr
            if not e.XShmAttach(self._dpy, ctypes.byref(info)):
                self._libc.shmdt(addr)
                self._libc.shmctl(shmid, IPC_RMID, None)
                return
            self._x.XSync(self._dpy, 0)
            # Mark for removal now; the segment lives until both sides detach.
            self._libc.shmctl(shmid, IPC_RMID, None)
            self._shm = info
            self._shm_image = image
            self._shm_size = size
        except (AttributeError, OSError):
            self._shm = None
            self._shm_image = None

    def _load_keymap(self):
        """Map each keysym to (keycode, shift level) and find a spare keycode."""
        low = ctypes.c_int()
        high = ctypes.c_int()
        self._x.XDisplayKeycodes(self._dpy, ctypes.byref(low), ctypes.byref(high))
        count = high.value - low.value + 1
        per = ctypes.c_int()
        mapping = self._x.XGetKeyboardMapping(self._dpy, low.value, count, ctypes.byref(per))
        try:
            for index in range(count):
                keycode = low.value + index
                syms = [mapping[index * per.value + level] for level in range(per.value)]
                if not any(syms):
                    self._spare_keycodes.append(keycode)
                    continue
                for level, sym in enumerate(syms[:2]):
                    if sym and sym not in self._keymap:
                        self._keymap[sym] = (keycode, level)
        finally:
            self._x.XFree(mapping)
        self._keysyms_per_code = per.value
        self._shift_code = self._x.XKeysymToKeycode(self._dpy, self._x.XStringToKeysym(b"Shift_L"))

    # -- input ---------------------------------------------------------------

    def move(self, x, y):
        with self._lock:
            self._xtst.XTestFakeMotionEvent(self._dpy, -1, int(x), int(y), 0)
            self._x.XFlush(self._dpy)
            self._last_pointer = (int(x), int(y))

    def button(self, number, press):
        with self._lock:
            self._xtst.XTestFakeButtonEvent(self._dpy, int(number), 1 if press else 0, 0)
            self._x.XFlush(self._dpy)

    def click(self, x, y, button=1, count=1):
        with self._lock:
            self._xtst.XTestFakeMotionEvent(self._dpy, -1, int(x), int(y), 0)
            for _ in range(count):
                self._xtst.XTestFakeButtonEvent(self._dpy, button, 1, 0)
                self._xtst.XTestFakeButtonEvent(self._dpy, button, 0, 0)
            self._x.XFlush(self._dpy)
            self._last_pointer = (int(x), int(y))

    def scroll(self, x, y, dx=0, dy=0):
        """Scroll by wheel clicks. dy > 0 scrolls down, dx > 0 scrolls right."""
        with self._lock:
            self._xtst.XTestFakeMotionEvent(self._dpy, -1, int(x), int(y), 0)
            for button, amount in ((5 if dy > 0 else 4, abs(int(dy))), (7 if dx > 0 else 6, abs(int(dx)))):
                for _ in range(amount):
                    self._xtst.XTestFakeButtonEvent(self._dpy, button, 1, 0)
                    self._xtst.XTestFakeButtonEvent(self._dpy, button, 0, 0)
            self._x.XFlush(self._dpy)
            self._last_pointer = (int(x), int(y))

    def keysym(self, name):
        """Return the X keysym for a key name such as 'Return' or 'a'."""
        sym = self._x.XStringToKeysym(name.encode())
        return sym

    def key_combo(self, keysyms):
        """Press keysyms in order, then release them in reverse (a chord)."""
        with self._lock:
            pressed = []
            try:
                for sym in keysyms:
                    code = self._x.XKeysymToKeycode(self._dpy, sym)
                    if not code:
                        code = self._bind_scratch(sym)
                        self._x.XSync(self._dpy, 0)
                        time.sleep(BIND_SETTLE_SECONDS)
                    self._xtst.XTestFakeKeyEvent(self._dpy, code, 1, 0)
                    pressed.append(code)
            finally:
                for code in reversed(pressed):
                    self._xtst.XTestFakeKeyEvent(self._dpy, code, 0, 0)
                self._x.XFlush(self._dpy)

    @staticmethod
    def _char_keysym(char):
        if char == "\n":
            return 0xFF0D  # Return
        if char == "\t":
            return 0xFF09  # Tab
        point = ord(char)
        return point if (0x20 <= point <= 0x7E or 0xA0 <= point <= 0xFF) else 0x01000000 | point

    def type_text(self, text):
        """Type text exactly, character by character, including Unicode.

        Characters the keyboard map lacks are bound to spare keycodes up
        front, in one batch, and apps get a moment to reload the map
        before any key is sent. Rebinding a code in the middle of typing
        races the app's own key lookup (the classic xdotool bug).
        """
        syms = [self._char_keysym(char) for char in text]
        capacity = max(1, len(self._spare_keycodes) + len(self._bound))
        start = 0
        while start < len(syms):
            missing = []
            end = start
            while end < len(syms):
                sym = syms[end]
                if sym not in self._keymap and sym not in self._bound and sym not in missing:
                    if len(missing) >= capacity:
                        break
                    missing.append(sym)
                end += 1
            with self._lock:
                if missing:
                    keep = set(syms[start:end])
                    for sym in missing:
                        self._bind_scratch(sym, keep)
                    self._x.XSync(self._dpy, 0)
                    time.sleep(BIND_SETTLE_SECONDS)
                for sym in syms[start:end]:
                    self._send_keysym(sym)
                self._x.XFlush(self._dpy)
            start = end

    def _send_keysym(self, sym):
        entry = self._keymap.get(sym)
        if entry is None:
            code, level = self._bound[sym], 0
        else:
            code, level = entry
        if level == 1:
            self._xtst.XTestFakeKeyEvent(self._dpy, self._shift_code, 1, 0)
        self._xtst.XTestFakeKeyEvent(self._dpy, code, 1, 0)
        self._xtst.XTestFakeKeyEvent(self._dpy, code, 0, 0)
        if level == 1:
            self._xtst.XTestFakeKeyEvent(self._dpy, self._shift_code, 0, 0)

    def _bind_scratch(self, sym, keep=()):
        """Point a spare keycode at a keysym the keyboard map lacks.

        Bound symbols keep their code, so typing the same symbol again
        costs nothing. When every spare code is in use, the oldest
        binding that the current text does not need is recycled.
        """
        if sym in self._bound:
            return self._bound[sym]
        if self._spare_keycodes:
            code = self._spare_keycodes.pop(0)
        else:
            victim = next((old for old in self._bound if old not in keep), None)
            if victim is None:
                raise ValueError(f"Cannot type keysym 0x{sym:x}: no spare keycode")
            code = self._bound.pop(victim)
        per = self._keysyms_per_code
        syms = (ctypes.c_ulong * per)(*([sym, sym] + [0] * (per - 2)))
        self._x.XChangeKeyboardMapping(self._dpy, code, per, syms, 1)
        self._bound[sym] = code
        return code

    def release_bindings(self):
        """Give back every spare keycode we bound (restores the key map)."""
        with self._lock:
            per = self._keysyms_per_code
            empty = (ctypes.c_ulong * per)()
            for code in self._bound.values():
                self._x.XChangeKeyboardMapping(self._dpy, code, per, empty, 1)
                self._spare_keycodes.append(code)
            self._bound.clear()
            self._x.XSync(self._dpy, 0)

    def sync(self):
        with self._lock:
            self._x.XSync(self._dpy, 0)

    # -- state ----------------------------------------------------------------

    def pointer(self):
        root = ctypes.c_ulong()
        child = ctypes.c_ulong()
        rx, ry, wx, wy = (ctypes.c_int() for _ in range(4))
        mask = ctypes.c_uint()
        with self._lock:
            self._x.XQueryPointer(
                self._dpy, self._root, ctypes.byref(root), ctypes.byref(child),
                ctypes.byref(rx), ctypes.byref(ry), ctypes.byref(wx), ctypes.byref(wy), ctypes.byref(mask),
            )
        return rx.value, ry.value

    def keys_down(self, keysym_names):
        """Return True if any named key is held right now (for the kill switch)."""
        state = (ctypes.c_char * 32)()
        with self._lock:
            self._x.XQueryKeymap(self._dpy, state)
            raw = bytes(state)
            for name in keysym_names:
                code = self._x.XKeysymToKeycode(self._dpy, self._x.XStringToKeysym(name.encode()))
                if code and raw[code // 8] & (1 << (code % 8)):
                    return True
        return False

    def active_window_title(self):
        """Return the focused window's title from the window manager, or ''."""
        try:
            with self._lock:
                active = self._get_property(self._root, b"_NET_ACTIVE_WINDOW")
                window = int.from_bytes(active[:8], "little") if active and len(active) >= 8 else 0
                if not window:
                    focus = ctypes.c_ulong()
                    revert = ctypes.c_int()
                    self._x.XGetInputFocus(self._dpy, ctypes.byref(focus), ctypes.byref(revert))
                    window = focus.value if focus.value > 1 else 0
                if not window:
                    return ""
                title = self._get_property(window, b"_NET_WM_NAME") or self._get_property(window, b"WM_NAME")
            return (title or b"").decode("utf-8", "replace")
        except OSError:
            return ""

    def _get_property(self, window, name):
        atom = self._x.XInternAtom(self._dpy, name, 1)
        if not atom:
            return None
        actual_type = ctypes.c_ulong()
        actual_format = ctypes.c_int()
        nitems = ctypes.c_ulong()
        after = ctypes.c_ulong()
        data = ctypes.c_void_p()
        status = self._x.XGetWindowProperty(
            self._dpy, window, atom, 0, 1024, 0, 0,  # AnyPropertyType
            ctypes.byref(actual_type), ctypes.byref(actual_format), ctypes.byref(nitems),
            ctypes.byref(after), ctypes.byref(data),
        )
        if status != 0 or not data.value:
            return None
        try:
            unit = {8: 1, 16: 2, 32: ctypes.sizeof(ctypes.c_long)}.get(actual_format.value, 1)
            return ctypes.string_at(data.value, nitems.value * unit)
        finally:
            self._x.XFree(data)

    # -- capture --------------------------------------------------------------

    def capture(self):
        """Grab the whole screen as a BGRX Frame."""
        with self._lock:
            if self._shm_image is not None:
                ok = self._xext.XShmGetImage(self._dpy, self._root, self._shm_image, 0, 0, ALL_PLANES)
                if ok:
                    image = self._shm_image.contents
                    raw = ctypes.string_at(image.data, image.bytes_per_line * image.height)
                    return Frame(image.width, image.height, raw, image.bytes_per_line, "BGRX")
            image_p = self._x.XGetImage(self._dpy, self._root, 0, 0, self.width, self.height, ALL_PLANES, ZPIXMAP)
            if not image_p:
                raise X11Unavailable("XGetImage failed")
            image = image_p.contents
            try:
                if image.bits_per_pixel != 32:
                    raise X11Unavailable(f"Unsupported pixel depth {image.bits_per_pixel}")
                raw = ctypes.string_at(image.data, image.bytes_per_line * image.height)
                return Frame(image.width, image.height, raw, image.bytes_per_line, "BGRX")
            finally:
                self._x.XFree(image.data)
                self._x.XFree(image_p)

    def open_watcher(self):
        """A second X connection for the live view (polls fast with MIT-SHM)."""
        return X11Backend(self.display_name)

    watch_by_damage = False

    def close(self):
        if self._dpy:
            self.release_bindings()
        with self._lock:
            if self._dpy:
                if self._shm is not None:
                    self._xext.XShmDetach(self._dpy, ctypes.byref(self._shm))
                    self._x.XSync(self._dpy, 0)
                    self._libc.shmdt(self._shm.shmaddr)
                    self._shm = None
                    self._shm_image = None
                self._x.XCloseDisplay(self._dpy)
                self._dpy = None
