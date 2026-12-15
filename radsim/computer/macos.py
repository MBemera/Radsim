"""macOS backend: Quartz events for input, CoreGraphics for capture.

Uses ctypes against the system frameworks, so no PyObjC is needed.
Typing goes through CGEventKeyboardSetUnicodeString, so any character
types correctly whatever the keyboard layout.

Needs two macOS permissions for the terminal that runs RadSim:
Screen Recording (to see) and Accessibility (to act). Skydive needs the
same two.

Status: written to Apple's documented C APIs but not yet run on a Mac
in RadSim's test runs (the sandbox is Linux). Run
`python -m benchmarks.computer_use.bench --backend macos --live` on a
Mac to check it.
"""

import ctypes
import ctypes.util
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from .frames import Frame

K_CG_HID_EVENT_TAP = 0
K_CG_EVENT_SOURCE_STATE_HID = 1
EVENT = {
    "left_down": 1, "left_up": 2, "right_down": 3, "right_up": 4, "moved": 5,
    "left_dragged": 6, "other_down": 25, "other_up": 26,
}
K_CG_MOUSE_EVENT_CLICK_STATE = 1
K_CG_SCROLL_UNIT_LINE = 1
FLAGS = {"Shift_L": 0x00020000, "Control_L": 0x00040000, "Alt_L": 0x00080000, "Super_L": 0x00100000}

# Virtual key codes (Carbon kVK_*) for named keys.
VK = {
    "Return": 36, "Tab": 48, "space": 49, "BackSpace": 51, "Escape": 53, "Delete": 117,
    "Home": 115, "End": 119, "Prior": 116, "Next": 121, "Left": 123, "Right": 124, "Down": 125, "Up": 126,
    "Super_L": 55, "Shift_L": 56, "Caps_Lock": 57, "Alt_L": 58, "Control_L": 59,
    "F1": 122, "F2": 120, "F3": 99, "F4": 118, "F5": 96, "F6": 97, "F7": 98, "F8": 100,
    "F9": 101, "F10": 109, "F11": 103, "F12": 111,
}
# US ANSI positions for letters, digits and punctuation used in shortcuts.
VK_CHARS = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12,
    "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23,
    "=": 24, "9": 25, "7": 26, "-": 27, "8": 28, "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34,
    "p": 35, "l": 37, "j": 38, "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43, "/": 44, "n": 45, "m": 46,
    ".": 47, "`": 50, "plus": 24, "minus": 27, "comma": 43, "period": 47, "slash": 44,
}


class CGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


class MacBackend:
    name = "macos"

    def __init__(self):
        cg_path = ctypes.util.find_library("CoreGraphics") or "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics"
        cf_path = ctypes.util.find_library("CoreFoundation") or "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
        self._cg = ctypes.CDLL(cg_path)
        self._cf = ctypes.CDLL(cf_path)
        self._declare()
        self._display = self._cg.CGMainDisplayID()
        # Input uses points; capture returns pixels (2x on Retina). The
        # session scales model coordinates to points.
        self.width = int(self._cg.CGDisplayPixelsWide(self._display))
        self.height = int(self._cg.CGDisplayPixelsHigh(self._display))
        self._use_screencapture = False

    def _declare(self):
        cg, cf = self._cg, self._cf
        cg.CGMainDisplayID.restype = ctypes.c_uint32
        cg.CGDisplayPixelsWide.restype = ctypes.c_size_t
        cg.CGDisplayPixelsWide.argtypes = [ctypes.c_uint32]
        cg.CGDisplayPixelsHigh.restype = ctypes.c_size_t
        cg.CGDisplayPixelsHigh.argtypes = [ctypes.c_uint32]
        cg.CGEventCreateMouseEvent.restype = ctypes.c_void_p
        cg.CGEventCreateMouseEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint32, CGPoint, ctypes.c_uint32]
        cg.CGEventCreateKeyboardEvent.restype = ctypes.c_void_p
        cg.CGEventCreateKeyboardEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint16, ctypes.c_bool]
        cg.CGEventKeyboardSetUnicodeString.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_uint16)]
        cg.CGEventSetFlags.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
        cg.CGEventSetIntegerValueField.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int64]
        cg.CGEventPost.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
        cg.CGEventCreate.restype = ctypes.c_void_p
        cg.CGEventCreate.argtypes = [ctypes.c_void_p]
        cg.CGEventGetLocation.restype = CGPoint
        cg.CGEventGetLocation.argtypes = [ctypes.c_void_p]
        cg.CGEventSourceKeyState.restype = ctypes.c_bool
        cg.CGEventSourceKeyState.argtypes = [ctypes.c_int32, ctypes.c_uint16]
        cg.CGEventCreateScrollWheelEvent2.restype = ctypes.c_void_p
        cg.CGEventCreateScrollWheelEvent2.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_int32, ctypes.c_int32, ctypes.c_int32,
        ]
        cg.CGDisplayCreateImage.restype = ctypes.c_void_p
        cg.CGDisplayCreateImage.argtypes = [ctypes.c_uint32]
        for name in ("CGImageGetWidth", "CGImageGetHeight", "CGImageGetBytesPerRow", "CGImageGetBitsPerPixel"):
            getattr(cg, name).restype = ctypes.c_size_t
            getattr(cg, name).argtypes = [ctypes.c_void_p]
        cg.CGImageGetDataProvider.restype = ctypes.c_void_p
        cg.CGImageGetDataProvider.argtypes = [ctypes.c_void_p]
        cg.CGDataProviderCopyData.restype = ctypes.c_void_p
        cg.CGDataProviderCopyData.argtypes = [ctypes.c_void_p]
        cf.CFDataGetBytePtr.restype = ctypes.c_void_p
        cf.CFDataGetBytePtr.argtypes = [ctypes.c_void_p]
        cf.CFDataGetLength.restype = ctypes.c_long
        cf.CFDataGetLength.argtypes = [ctypes.c_void_p]
        cf.CFRelease.argtypes = [ctypes.c_void_p]

    # -- input -------------------------------------------------------------

    def _post(self, event):
        if event:
            self._cg.CGEventPost(K_CG_HID_EVENT_TAP, event)
            self._cf.CFRelease(event)

    def _mouse(self, kind, x, y, button=0, clicks=None):
        event = self._cg.CGEventCreateMouseEvent(None, EVENT[kind], CGPoint(x, y), button)
        if clicks is not None:
            self._cg.CGEventSetIntegerValueField(event, K_CG_MOUSE_EVENT_CLICK_STATE, clicks)
        self._post(event)

    def move(self, x, y):
        self._mouse("moved", x, y)

    def button(self, number, press):
        x, y = self.pointer()
        names = {1: ("left_down", "left_up", 0), 3: ("right_down", "right_up", 1), 2: ("other_down", "other_up", 2)}
        down, up, cg_button = names[number]
        self._mouse(down if press else up, x, y, cg_button)

    def click(self, x, y, button=1, count=1):
        names = {1: ("left_down", "left_up", 0), 3: ("right_down", "right_up", 1), 2: ("other_down", "other_up", 2)}
        down, up, cg_button = names[button]
        self._mouse("moved", x, y)
        for index in range(1, count + 1):
            # macOS reads click count from the event, not from timing.
            self._mouse(down, x, y, cg_button, clicks=index)
            self._mouse(up, x, y, cg_button, clicks=index)

    def scroll(self, x, y, dx=0, dy=0):
        self._mouse("moved", x, y)
        # Positive wheel1 scrolls up on macOS; RadSim's dy > 0 means down.
        event = self._cg.CGEventCreateScrollWheelEvent2(None, K_CG_SCROLL_UNIT_LINE, 2, -int(dy), -int(dx), 0)
        self._post(event)

    def keysym(self, name):
        return name  # The session passes names through; we map them in key_combo.

    def key_combo(self, names):
        flags = 0
        codes = []
        for name in names:
            if name in FLAGS:
                flags |= FLAGS[name]
            code = VK.get(name, VK_CHARS.get(name.lower() if len(name) == 1 else name))
            if code is None:
                raise ValueError(f"Unknown key {name!r} on macOS")
            codes.append(code)
        for code in codes:
            event = self._cg.CGEventCreateKeyboardEvent(None, code, True)
            self._cg.CGEventSetFlags(event, flags)
            self._post(event)
        for code in reversed(codes):
            event = self._cg.CGEventCreateKeyboardEvent(None, code, False)
            self._cg.CGEventSetFlags(event, flags)
            self._post(event)

    def type_text(self, text):
        for char in text:
            if char == "\n":
                self.key_combo(["Return"])
                continue
            units = char.encode("utf-16-le")
            buffer = (ctypes.c_uint16 * (len(units) // 2)).from_buffer_copy(units)
            for down in (True, False):
                event = self._cg.CGEventCreateKeyboardEvent(None, 0, down)
                self._cg.CGEventKeyboardSetUnicodeString(event, len(buffer), buffer)
                self._post(event)

    def sync(self):
        pass

    # -- state ---------------------------------------------------------------

    def pointer(self):
        event = self._cg.CGEventCreate(None)
        point = self._cg.CGEventGetLocation(event)
        self._cf.CFRelease(event)
        return int(point.x), int(point.y)

    def keys_down(self, names):
        return any(
            self._cg.CGEventSourceKeyState(K_CG_EVENT_SOURCE_STATE_HID, VK[name]) for name in names if name in VK
        )

    def active_window_title(self):
        """Front app name via System Events (slow, only used by the guard)."""
        try:
            completed = subprocess.run(
                ["osascript", "-e", 'tell application "System Events" to get name of first application process whose frontmost is true'],
                capture_output=True, text=True, timeout=1,
            )
            return completed.stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            return ""

    # -- capture ---------------------------------------------------------------

    def capture(self):
        if not self._use_screencapture:
            image = self._cg.CGDisplayCreateImage(self._display)
            if image:
                try:
                    return self._frame_from_cgimage(image)
                finally:
                    self._cf.CFRelease(image)
            # Newer macOS can refuse the old call; fall back for good.
            self._use_screencapture = True
        return self._capture_with_tool()

    def _frame_from_cgimage(self, image):
        width = self._cg.CGImageGetWidth(image)
        height = self._cg.CGImageGetHeight(image)
        stride = self._cg.CGImageGetBytesPerRow(image)
        if self._cg.CGImageGetBitsPerPixel(image) != 32:
            raise RuntimeError("Unexpected screen pixel format")
        data = self._cg.CGDataProviderCopyData(self._cg.CGImageGetDataProvider(image))
        try:
            raw = ctypes.string_at(self._cf.CFDataGetBytePtr(data), self._cf.CFDataGetLength(data))
        finally:
            self._cf.CFRelease(data)
        return Frame(width, height, raw, stride, "BGRX")

    def _capture_with_tool(self):
        if not shutil.which("screencapture"):
            raise RuntimeError("No way to capture the screen on this Mac")
        try:
            from PIL import Image
        except ImportError as error:
            raise RuntimeError("Install Pillow for the screencapture fallback: pip install pillow") from error
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "shot.bmp"
            subprocess.run(["screencapture", "-x", "-t", "bmp", str(path)], check=True, timeout=10)
            with Image.open(path) as picture:
                picture = picture.convert("RGBX")
                return Frame(picture.width, picture.height, picture.tobytes(), picture.width * 4, "RGBX")
