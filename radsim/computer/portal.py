"""GNOME, KDE and other Wayland desktops: the xdg-desktop-portal backend.

GNOME (Mutter) and KDE (KWin) do not offer the wlroots protocols that the
native Wayland backend uses. What they offer is the desktop portal:

* RemoteDesktop: pointer and keyboard input (by keysym, so no keymap).
* ScreenCast: a continuous PipeWire video stream of a monitor. This is
  the closest thing to Skydive's live capture: the desktop sends a new
  frame only when the screen changes.
* Screenshot: one picture per call (slow; used only when no PipeWire
  reader is available).

The first start shows the desktop's own "allow remote control and screen
sharing" dialog. RadSim asks for a restore token so later starts can skip
it (persist_mode 2, kept in ~/.radsim/portal-restore-token). The user can
revoke it in the desktop's settings.

Frames are read with GStreamer's pipewiresrc (gst-launch-1.0, part of
every GNOME and KDE install with PipeWire). RadSim does not link a
PipeWire library itself.
"""

import ctypes
import ctypes.util
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import unquote, urlparse

from .dbus_min import Bus, DBusError, Variant
from .frames import Frame

PORTAL = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
REMOTE = "org.freedesktop.portal.RemoteDesktop"
CAST = "org.freedesktop.portal.ScreenCast"
SHOT = "org.freedesktop.portal.Screenshot"
TOKEN_FILE = Path.home() / ".radsim" / "portal-restore-token"
BUTTON_CODES = {1: 0x110, 2: 0x112, 3: 0x111}  # evdev BTN_LEFT, BTN_MIDDLE, BTN_RIGHT
NO_REPLY = 0x1


class PortalError(RuntimeError):
    pass


def _keysym_lookup():
    """xkb_keysym_from_name from libxkbcommon (on every Wayland desktop)."""
    path = ctypes.util.find_library("xkbcommon")
    if not path:
        return None
    try:
        lib = ctypes.CDLL(path)
    except OSError:
        return None
    lib.xkb_keysym_from_name.argtypes = [ctypes.c_char_p, ctypes.c_int]
    lib.xkb_keysym_from_name.restype = ctypes.c_uint32
    return lambda name: lib.xkb_keysym_from_name(name.encode(), 0)


_FALLBACK_KEYSYMS = {
    "Return": 0xFF0D, "Escape": 0xFF1B, "Tab": 0xFF09, "BackSpace": 0xFF08, "Delete": 0xFFFF, "Insert": 0xFF63,
    "Home": 0xFF50, "End": 0xFF57, "Prior": 0xFF55, "Next": 0xFF56, "Up": 0xFF52, "Down": 0xFF54,
    "Left": 0xFF51, "Right": 0xFF53, "Control_L": 0xFFE3, "Shift_L": 0xFFE1, "Alt_L": 0xFFE9,
    "Super_L": 0xFFEB, "Caps_Lock": 0xFFE5, "Print": 0xFF61, "Menu": 0xFF67, "space": 0x20,
    "plus": 0x2B, "minus": 0x2D, "comma": 0x2C, "period": 0x2E, "slash": 0x2F,
}
_FALLBACK_KEYSYMS.update({f"F{n}": 0xFFBE + n - 1 for n in range(1, 25)})


def char_keysym(char):
    if char == "\n":
        return 0xFF0D
    if char == "\t":
        return 0xFF09
    code = ord(char)
    if 0x20 <= code <= 0x7E or 0xA0 <= code <= 0xFF:
        return code
    return 0x01000000 + code


class _FrameReader:
    """Reads raw BGRx frames from a PipeWire node through gst-launch-1.0."""

    def __init__(self, fd, node, width, height):
        self.width, self.height = width, height
        command = [
            shutil.which("gst-launch-1.0") or "gst-launch-1.0", "-q",
            "pipewiresrc", f"fd={fd}", f"path={node}", "always-copy=true", "do-timestamp=true",
            "!", "videoconvert", "!", "videoscale",
            "!", f"video/x-raw,format=BGRx,width={width},height={height}",
            "!", "fdsink", "fd=1", "sync=false",
        ]
        self.proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, pass_fds=(fd,), bufsize=0)
        self.size = width * height * 4
        self.frame = None
        self.seq = 0
        self.at = 0.0
        self.error = None
        self._new = threading.Condition()
        self.thread = threading.Thread(target=self._read, name="radsim-portal-frames", daemon=True)
        self.thread.start()

    def _read(self):
        stream = self.proc.stdout
        try:
            while True:
                data = bytearray(self.size)
                view = memoryview(data)
                got = 0
                while got < self.size:
                    count = stream.readinto(view[got:])
                    if not count:
                        raise EOFError("the screen stream ended")
                    got += count
                frame = Frame(self.width, self.height, bytes(data), self.width * 4, "BGRX")
                with self._new:
                    self.frame, self.seq, self.at = frame, self.seq + 1, time.monotonic()
                    self._new.notify_all()
        except (EOFError, OSError, ValueError) as error:
            with self._new:
                self.error = error
                self._new.notify_all()

    def latest(self, after_seq=None, timeout=2.0):
        with self._new:
            self._new.wait_for(
                lambda: self.error is not None or (self.frame is not None and (after_seq is None or self.seq > after_seq)),
                timeout,
            )
            if self.frame is None:
                detail = self.proc.stderr.read1(2000).decode(errors="replace") if self.error else ""
                raise PortalError(f"No picture from the screen stream. {self.error or ''} {detail}".strip())
            return self.frame, self.seq

    def close(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.proc.kill()


class PortalBackend:
    """Screen and input through xdg-desktop-portal (GNOME, KDE, others)."""

    name = "portal"
    watch_by_damage = True  # the desktop sends frames only when something changed
    capture_has_cursor = False  # cursor_mode hidden: the pointer is not drawn into frames
    live_pointer = False  # the portal does not report where the user's pointer is

    def __init__(self, input_devices=True, bus=None, dialog_timeout=180):
        self.bus = bus or Bus()
        self.sender = self.bus.unique_name.lstrip(":").replace(".", "_")
        self._token = 0
        self.dialog_timeout = dialog_timeout
        self.has = {iface: self._version(iface) for iface in (REMOTE, CAST, SHOT)}
        self.session = None
        self.stream = None
        self.reader = None
        self.input_devices = bool(input_devices and self.has[REMOTE])
        self._last_pos = (0, 0)
        lookup = _keysym_lookup()
        self._lookup = lookup
        if self.has[CAST] or self.has[REMOTE]:
            self._start_session()
        elif not self.has[SHOT]:
            raise PortalError("The desktop portal offers neither ScreenCast nor Screenshot.")
        if self.reader is None:
            frame = self._screenshot()
            self.width, self.height = frame.width, frame.height

    # -- portal plumbing ---------------------------------------------------------

    def _version(self, interface):
        try:
            (value,) = self.bus.call(PORTAL, PORTAL_PATH, "org.freedesktop.DBus.Properties", "Get", "ss", (interface, "version"))
            return value
        except DBusError:
            return 0

    def _request(self, interface, member, signature, args, options):
        self._token += 1
        token = f"radsim{os.getpid()}_{self._token}"
        path = f"/org/freedesktop/portal/desktop/request/{self.sender}/{token}"
        self.bus.add_match(f"type='signal',interface='org.freedesktop.portal.Request',member='Response',path='{path}'")
        options = dict(options, handle_token=Variant("s", token))
        self.bus.call(PORTAL, PORTAL_PATH, interface, member, signature + "a{sv}", tuple(args) + (options,))
        reply = self.bus.wait_signal(lambda message: message.path == path and message.member == "Response", self.dialog_timeout)
        if reply is None:
            raise PortalError(f"The desktop did not answer {member} (a permission dialog may be waiting on screen).")
        code, results = reply.body
        if code == 1:
            raise PortalError("You declined screen sharing or remote control in the desktop's dialog.")
        if code != 0:
            raise PortalError(f"the desktop portal refused {member}")
        return results

    def _start_session(self):
        remote = self.input_devices
        base = REMOTE if remote else CAST
        self._token += 1
        results = self._request(base, "CreateSession", "", (), {"session_handle_token": Variant("s", f"radsim_s{self._token}")})
        self.session = results["session_handle"]
        restore = TOKEN_FILE.read_text().strip() if TOKEN_FILE.exists() else ""
        if remote:
            options = {"types": Variant("u", 3)}  # keyboard | pointer
            if self.has[REMOTE] >= 2:
                options["persist_mode"] = Variant("u", 2)
                if restore:
                    options["restore_token"] = Variant("s", restore)
            self._request(REMOTE, "SelectDevices", "o", (self.session,), options)
        if self.has[CAST]:
            options = {"types": Variant("u", 1), "multiple": Variant("b", False), "cursor_mode": Variant("u", 1)}
            if not remote and self.has[CAST] >= 4:
                options["persist_mode"] = Variant("u", 2)
                if restore:
                    options["restore_token"] = Variant("s", restore)
            self._request(CAST, "SelectSources", "o", (self.session,), options)
        results = self._request(base, "Start", "os", (self.session, ""), {})
        token = results.get("restore_token")
        if token:
            TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
            TOKEN_FILE.write_text(token)
            TOKEN_FILE.chmod(0o600)
        streams = results.get("streams") or []
        if remote and not (results.get("devices", 3) & 2):
            raise PortalError("The desktop did not grant pointer control.")
        if not streams:
            return
        node, props = streams[0]
        self.stream = node
        self.width, self.height = props.get("size", (0, 0))
        if self.has[CAST] and shutil.which("gst-launch-1.0") and self.width:
            (fd,) = self.bus.call(PORTAL, PORTAL_PATH, CAST, "OpenPipeWireRemote", "oa{sv}", (self.session, {}))
            self.reader = _FrameReader(fd, node, self.width, self.height)
            try:
                self.reader.latest(timeout=5.0)
            finally:
                os.close(fd)

    def _screenshot(self):
        from PIL import Image

        results = self._request(SHOT, "Screenshot", "s", ("",), {"interactive": Variant("b", False)})
        path = unquote(urlparse(results["uri"]).path)
        try:
            image = Image.open(path).convert("RGBA")
        finally:
            try:
                os.unlink(path)  # the portal saves to Pictures; do not leave copies behind
            except OSError:
                pass
        r, g, b, a = image.split()
        raw = Image.merge("RGBA", (b, g, r, a)).tobytes()
        return Frame(image.width, image.height, raw, image.width * 4, "BGRX")

    def _notify(self, member, signature, *args):
        self.bus.send(1, PORTAL_PATH, REMOTE, member, PORTAL, "oa{sv}" + signature, (self.session, {}) + args, flags=NO_REPLY)

    def _need_input(self):
        if not self.input_devices or self.stream is None:
            raise PortalError("This desktop's portal gives no remote-control (RemoteDesktop) access, so RadSim can look but not act.")

    # -- screen ----------------------------------------------------------------

    def capture(self, wait_for_damage=False, timeout=2.0):
        if self.reader is None:
            return self._screenshot()
        if wait_for_damage:
            _, seq = self.reader.latest(timeout=timeout)
            frame, _ = self.reader.latest(after_seq=seq, timeout=timeout)
            return frame
        frame, _ = self.reader.latest(timeout=timeout)
        return frame

    def open_watcher(self):
        return _Watcher(self)

    # -- pointer ---------------------------------------------------------------

    def move(self, x, y):
        self._need_input()
        x = max(0, min(self.width - 1, int(x)))
        y = max(0, min(self.height - 1, int(y)))
        self._notify("NotifyPointerMotionAbsolute", "udd", self.stream, float(x), float(y))
        self._last_pos = (x, y)

    def button(self, number, press):
        self._need_input()
        self._notify("NotifyPointerButton", "iu", BUTTON_CODES.get(number, 0x110), 1 if press else 0)

    def click(self, x, y, button=1, count=1):
        self.move(x, y)
        for _ in range(count):
            self.button(button, True)
            self.button(button, False)

    def scroll(self, x, y, dx=0, dy=0):
        self.move(x, y)
        for axis, steps in ((0, dy), (1, dx)):
            if steps:
                self._notify("NotifyPointerAxisDiscrete", "ui", axis, int(steps))

    def pointer(self):
        return self._last_pos

    # -- keyboard --------------------------------------------------------------

    def keysym(self, name):
        if len(name) == 1:
            return char_keysym(name)
        value = self._lookup(name) if self._lookup else 0
        return value or _FALLBACK_KEYSYMS.get(name, 0)

    def _key(self, sym, press):
        self._notify("NotifyKeyboardKeysym", "iu", sym, 1 if press else 0)

    def key_combo(self, keysyms):
        self._need_input()
        for sym in keysyms:
            self._key(sym, True)
        for sym in reversed(keysyms):
            self._key(sym, False)

    def type_text(self, text):
        self._need_input()
        for char in text:
            sym = char_keysym(char)
            self._key(sym, True)
            self._key(sym, False)

    def keys_down(self, names):
        return False

    def active_window_title(self):
        return ""  # GNOME and KDE do not tell other apps which window is focused

    def sync(self):
        # Method calls run in order; a Get round trip proves the input before it was handled.
        self._version(REMOTE)

    def close(self):
        if self.reader is not None:
            self.reader.close()
        if self.session:
            try:
                self.bus.send(1, self.session, "org.freedesktop.portal.Session", "Close", PORTAL, flags=NO_REPLY)
            except OSError:
                pass
        self.bus.close()


class _Watcher:
    """The live view's handle: reads the same frame stream, never acts."""

    name = "portal"
    live_pointer = False

    def __init__(self, backend):
        self.backend = backend
        self.width, self.height = backend.width, backend.height

    def capture(self, wait_for_damage=False, timeout=2.0):
        return self.backend.capture(wait_for_damage, timeout)

    def close(self):
        pass
