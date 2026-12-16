"""macOS backend: Quartz events for input, CoreGraphics for capture.

Uses ctypes against the system frameworks, so no PyObjC is needed.
Typing goes through CGEventKeyboardSetUnicodeString, so any character
types correctly whatever the keyboard layout.

Needs two macOS permissions for the terminal that runs RadSim:
Screen Recording (to see) and Accessibility (to act). Skydive needs the
same two.

Live mode: macOS has no "tell me what changed" stream that plain ctypes
can use (ScreenCaptureKit needs Objective-C blocks), so the live view
polls CGDisplayCreateImage on its own thread. The image leaves out the
pointer, so a moving pointer is never taken for a change.

macOS 15 marks CGDisplayCreateImage as obsolete. If the call is missing
or gives no image, RadSim falls back to the screencapture tool, which is
slower (about 0.2 s a look) but needs nothing extra installed.

Status: written to Apple's documented C APIs and tested against a fake
CoreGraphics in tests/test_computer_macos.py, but not yet run on a real
Mac (the sandbox is Linux). Run
`python -m benchmarks.computer_use.bench --backend macos --live` on a
Mac to check it.
"""

import ctypes
import ctypes.util
import io
import shutil
import struct
import subprocess
import tempfile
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
K_CG_WINDOW_LIST_ON_SCREEN_ONLY = 1
K_CG_WINDOW_LIST_EXCLUDE_DESKTOP = 16
K_CF_NUMBER_INT_TYPE = 9
K_CF_STRING_ENCODING_UTF8 = 0x08000100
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
        # Newer macOS SDKs drop CGDisplayCreateImage; use the tool then.
        self._use_screencapture = not self._has_display_image
        self._closed = False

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
        self._has_display_image = hasattr(cg, "CGDisplayCreateImage")
        if self._has_display_image:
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
        # Front window, for the guard (fast; osascript is the fallback).
        self._has_window_list = hasattr(cg, "CGWindowListCopyWindowInfo")
        if self._has_window_list:
            cg.CGWindowListCopyWindowInfo.restype = ctypes.c_void_p
            cg.CGWindowListCopyWindowInfo.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
            cf.CFArrayGetCount.restype = ctypes.c_long
            cf.CFArrayGetCount.argtypes = [ctypes.c_void_p]
            cf.CFArrayGetValueAtIndex.restype = ctypes.c_void_p
            cf.CFArrayGetValueAtIndex.argtypes = [ctypes.c_void_p, ctypes.c_long]
            cf.CFDictionaryGetValue.restype = ctypes.c_void_p
            cf.CFDictionaryGetValue.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            cf.CFNumberGetValue.restype = ctypes.c_bool
            cf.CFNumberGetValue.argtypes = [ctypes.c_void_p, ctypes.c_long, ctypes.c_void_p]
            cf.CFStringGetCString.restype = ctypes.c_bool
            cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
            try:
                self._keys = {
                    name: ctypes.c_void_p.in_dll(cg, name).value
                    for name in ("kCGWindowLayer", "kCGWindowOwnerName", "kCGWindowName")
                }
            except ValueError:
                self._has_window_list = False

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
        """Front window as 'title - app', for the guard.

        Reads the window list (well under a millisecond). Window titles
        need the Screen Recording permission; without it only the app
        name comes back, which the guard can still match.
        """
        if self._has_window_list:
            try:
                title = self._front_window_title()
            except (OSError, ValueError):
                title = None
            if title is not None:
                return title
        try:
            completed = subprocess.run(
                ["osascript", "-e", 'tell application "System Events" to get name of first application process whose frontmost is true'],
                capture_output=True, text=True, timeout=1,
            )
            return completed.stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            return ""

    def _front_window_title(self):
        windows = self._cg.CGWindowListCopyWindowInfo(K_CG_WINDOW_LIST_ON_SCREEN_ONLY | K_CG_WINDOW_LIST_EXCLUDE_DESKTOP, 0)
        if not windows:
            return None
        try:
            for index in range(self._cf.CFArrayGetCount(windows)):
                info = self._cf.CFArrayGetValueAtIndex(windows, index)
                layer = ctypes.c_int(0)
                number = self._cf.CFDictionaryGetValue(info, self._keys["kCGWindowLayer"])
                if number and self._cf.CFNumberGetValue(number, K_CF_NUMBER_INT_TYPE, ctypes.byref(layer)) and layer.value != 0:
                    continue  # menu bar, Dock, overlays
                owner = self._cf_text(self._cf.CFDictionaryGetValue(info, self._keys["kCGWindowOwnerName"]))
                name = self._cf_text(self._cf.CFDictionaryGetValue(info, self._keys["kCGWindowName"]))
                if not owner:
                    continue
                return f"{name} - {owner}" if name else owner
            return ""
        finally:
            self._cf.CFRelease(windows)

    def _cf_text(self, value):
        if not value:
            return ""
        buffer = ctypes.create_string_buffer(1024)
        if not self._cf.CFStringGetCString(value, buffer, len(buffer), K_CF_STRING_ENCODING_UTF8):
            return ""
        return buffer.value.decode("utf-8", "replace")

    # -- capture ---------------------------------------------------------------

    capture_has_cursor = False  # CGDisplayCreateImage leaves the pointer out
    live_pointer = True  # pointer() reads the real pointer
    watch_by_damage = False  # the live view polls

    def capture(self, wait_for_damage=False, timeout=2.0):
        if wait_for_damage:
            raise ValueError("The macOS backend has no damage events; the live view polls")
        if self._closed:
            raise RuntimeError("The macOS backend is closed")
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

    def open_watcher(self):
        """The live view's handle. CoreGraphics capture is safe from a
        second thread, so the watcher shares this backend."""
        return _MacWatcher(self)

    def close(self):
        """Let go of any key or button RadSim may still hold, then stop."""
        if self._closed:
            return
        for name in ("Shift_L", "Control_L", "Alt_L", "Super_L"):
            if self.keys_down([name]):
                try:
                    event = self._cg.CGEventCreateKeyboardEvent(None, VK[name], False)
                    self._post(event)
                except OSError:
                    pass
        self._closed = True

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
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "shot.bmp"
            subprocess.run(["screencapture", "-x", "-t", "bmp", str(path)], check=True, timeout=10)
            data = path.read_bytes()
        frame = read_bmp(data)
        if frame is not None:
            return frame
        try:
            from PIL import Image
        except ImportError as error:
            raise RuntimeError("This screenshot format needs Pillow: pip install pillow") from error
        with Image.open(io.BytesIO(data)) as picture:
            picture = picture.convert("RGBX")
            return Frame(picture.width, picture.height, picture.tobytes(), picture.width * 4, "RGBX")


class _MacWatcher:
    """The live view's handle on macOS: takes pictures, never acts."""

    name = "macos"
    live_pointer = True

    def __init__(self, backend):
        self.backend = backend
        self.width, self.height = backend.width, backend.height

    def capture(self, wait_for_damage=False, timeout=2.0):
        return self.backend.capture(wait_for_damage, timeout)

    def close(self):
        pass


def read_bmp(data):
    """A 32-bit BMP (what screencapture writes) as a Frame, without Pillow.

    Returns None for any other kind, so the caller can try Pillow.
    """
    if len(data) < 54 or data[:2] != b"BM":
        return None
    offset, header = struct.unpack_from("<II", data, 10)
    width, height, _, bits, compression = struct.unpack_from("<iiHHI", data, 18)
    if bits != 32 or width <= 0 or height == 0:
        return None
    if compression == 3 or compression == 6:  # BI_BITFIELDS / BI_ALPHABITFIELDS
        # Masks follow a 40-byte header, or sit inside a V4/V5 header.
        red, green, blue = struct.unpack_from("<III", data, 14 + 40)
        if (red, green, blue) == (0x00FF0000, 0x0000FF00, 0x000000FF):
            pixel_format = "BGRX"
        elif (red, green, blue) == (0x000000FF, 0x0000FF00, 0x00FF0000):
            pixel_format = "RGBX"
        else:
            return None
    elif compression == 0:
        pixel_format = "BGRX"
    else:
        return None
    rows = abs(height)
    stride = width * 4
    pixels = data[offset:offset + stride * rows]
    if len(pixels) != stride * rows:
        return None
    if height > 0:  # stored bottom row first
        pixels = b"".join(pixels[row * stride:(row + 1) * stride] for row in range(rows - 1, -1, -1))
    return Frame(width, rows, pixels, stride, pixel_format)
