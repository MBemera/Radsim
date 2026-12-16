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
CLIP = "org.freedesktop.portal.Clipboard"
KEYMAP_SETTLE_S = 0.06
POINTER_SETTLE_S = 0.05
BURST_GAP_MS = 150
LOOK_QUIET_MS = 40  # a look waits this long after the last frame, if that frame is newer
LOOK_QUIET_MAX_MS = 200  # frames closer than this belong to one burst of changes
WL_COPY_SETTLE_S = 0.03
TEXT_MIME_TYPES = ["text/plain;charset=utf-8", "UTF8_STRING", "text/plain", "STRING", "TEXT"]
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


def _bytes_written(pid):
    """Bytes a process has written so far, from /proc (None if unknown)."""
    try:
        with open(f"/proc/{pid}/io") as handle:
            for line in handle:
                if line.startswith("wchar:"):
                    return int(line.split()[1])
    except (OSError, ValueError):
        return None
    return None


def _split_for_layout(text):
    """Split text into runs: plain ASCII (on every Latin layout) and the rest."""
    runs = []
    for char in text:
        paste = not (char in "\n\t" or 0x20 <= ord(char) <= 0x7E)
        if runs and runs[-1][1] == paste:
            runs[-1][0] += char
        else:
            runs.append([char, paste])
    return [(run, paste) for run, paste in runs]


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
        self.gap_ms = 0.0  # typical gap between frames while the screen changes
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
                now = time.monotonic()
                with self._new:
                    gap = (now - self.at) * 1000
                    if self.at and gap < BURST_GAP_MS:
                        # Frames in one burst of changes. A slow desktop (no GPU,
                        # a big screen) sends them far apart, and a quiet window
                        # shorter than this gap would call the screen still too soon.
                        self.gap_ms = gap if not self.gap_ms else 0.8 * self.gap_ms + 0.2 * gap
                    self.frame, self.seq, self.at = frame, self.seq + 1, now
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
        self.has = {iface: self._version(iface) for iface in (REMOTE, CAST, SHOT, CLIP)}
        self.clipboard = False
        self._keyboard_ready = False
        self._held = set()
        self._pointer_ready = False
        self.session = None
        self.stream = None
        self.reader = None
        self.stream_error = None
        self.input_devices = bool(input_devices and self.has[REMOTE])
        self._last_pos = (0, 0)
        lookup = _keysym_lookup()
        self._lookup = lookup
        if self.has[CAST] or self.has[REMOTE]:
            self._start_session()
        elif not self.has[SHOT]:
            raise PortalError("The desktop portal offers neither ScreenCast nor Screenshot.")
        if self.reader is None:
            try:
                frame = self._screenshot()
            except PortalError as error:
                if self.stream_error is None:
                    raise
                self.close()
                raise PortalError(
                    "The desktop granted control but gave RadSim no picture of the screen. "
                    f"Screen stream: {self.stream_error} Screenshot: {error} "
                    "Check that PipeWire and WirePlumber are running, then try again."
                ) from error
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
            if interface == SHOT:
                raise PortalError("The desktop refused the screenshot (or its dialog was declined).")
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
        if remote and self.has[CLIP]:
            # Typing works by keysym, and GNOME and KDE can only type keysyms
            # that the user's keyboard layout has. Text outside it (accents on
            # a US layout, emoji, other scripts) goes in by paste instead.
            try:
                self.bus.call(PORTAL, PORTAL_PATH, CLIP, "RequestClipboard", "oa{sv}", (self.session, {}))
            except DBusError:
                pass
        results = self._request(base, "Start", "os", (self.session, ""), {})
        self.clipboard = bool(results.get("clipboard_enabled"))
        if self.clipboard:
            self.bus.add_match(f"type='signal',interface='{CLIP}',member='SelectionTransfer'")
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
            except PortalError as error:
                # Some desktops grant the stream but never send a picture
                # (seen with KDE Plasma 5.27 in a headless session). Control
                # still works, so fall back to the slower Screenshot portal
                # for looks instead of failing the whole session.
                self.reader.close()
                self.reader = None
                if not self.has[SHOT]:
                    raise
                self.stream_error = str(error)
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
        # Wait for each reply. xdg-desktop-portal handles method calls on a
        # thread pool, so calls sent without waiting can reach the desktop out
        # of order: on GNOME a key release overtook its press, which left keys
        # held (auto-repeat) and dropped clicks. One local round trip per event
        # costs well under a millisecond and keeps the order exact.
        self.bus.call(PORTAL, PORTAL_PATH, REMOTE, member, "oa{sv}" + signature, (self.session, {}) + args)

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
        frame, seq = self.reader.latest(timeout=timeout)
        # The stream sends a frame only after the desktop has drawn a change,
        # so the newest frame can be a step behind a screen that is changing
        # right now (a window that just opened shows up empty first). If the
        # last frame is very recent, wait until the stream goes quiet. A still
        # screen costs nothing: its last frame is old and already true.
        quiet = min(max(LOOK_QUIET_MS, 1.5 * self.reader.gap_ms), LOOK_QUIET_MAX_MS) / 1000
        deadline = time.monotonic() + timeout
        while time.monotonic() - self.reader.at < quiet and time.monotonic() < deadline:
            wait = quiet - (time.monotonic() - self.reader.at)
            try:
                frame, seq = self.reader.latest(after_seq=seq, timeout=max(wait, 0.001))
            except PortalError:
                break
        return frame

    def open_watcher(self):
        return _Watcher(self)

    @property
    def frame_gap_ms(self):
        """How far apart the desktop sends frames while something changes."""
        return self.reader.gap_ms if self.reader is not None else 0.0

    # -- pointer ---------------------------------------------------------------

    def move(self, x, y):
        self._need_input()
        x = max(0, min(self.width - 1, int(x)))
        y = max(0, min(self.height - 1, int(y)))
        self._notify("NotifyPointerMotionAbsolute", "udd", self.stream, float(x), float(y))
        if not self._pointer_ready:
            # On GNOME a click right after the first move of a new session was
            # often lost: the app had not yet been told the pointer entered its
            # window. A short wait and the same move again, once per session,
            # fixed it in every run.
            self._pointer_ready = True
            time.sleep(POINTER_SETTLE_S)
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
        if not self._keyboard_ready:
            # On GNOME the first keys of a new session reach the app before it
            # has the session's keymap, and the app drops them. A Shift tap and
            # a short wait, once per session, lets the keymap land first.
            self._keyboard_ready = True
            shift = self.keysym("Shift_L")
            self._notify("NotifyKeyboardKeysym", "iu", shift, 1)
            self._notify("NotifyKeyboardKeysym", "iu", shift, 0)
            time.sleep(KEYMAP_SETTLE_S)
        self._notify("NotifyKeyboardKeysym", "iu", sym, 1 if press else 0)
        if press:
            self._held.add(sym)
        else:
            self._held.discard(sym)

    def release_all(self):
        """Let go of every key RadSim still holds, so no modifier stays stuck."""
        for sym in list(self._held):
            try:
                self._notify("NotifyKeyboardKeysym", "iu", sym, 0)
            except (DBusError, OSError):
                pass
        self._held.clear()

    def key_combo(self, keysyms):
        self._need_input()
        try:
            for sym in keysyms:
                self._key(sym, True)
        finally:
            for sym in reversed(keysyms):
                if sym in self._held:
                    self._key(sym, False)

    def type_text(self, text):
        self._need_input()
        for run, needs_paste in _split_for_layout(text):
            if needs_paste:
                # Keysyms outside the keyboard layout are dropped by GNOME and
                # KDE without an error, so such text must go in by paste.
                if self.clipboard:
                    self._paste(run)
                elif not self._paste_wl(run):
                    raise PortalError(
                        f"Cannot type {run!r}: it is not on the keyboard layout, and this desktop gave "
                        "RadSim no clipboard. Install wl-clipboard (wl-copy) so RadSim can paste it."
                    )
                continue
            for char in run:
                sym = char_keysym(char)
                self._key(sym, True)
                self._key(sym, False)

    def _paste_wl(self, text, timeout=1.5):
        """Paste through wl-copy when the portal has no Clipboard (KDE Plasma 5).

        wl-copy needs the compositor's data-control protocol, which KWin,
        Hyprland and Sway have. Returns False when that path is not there.
        The app reads a paste after Ctrl+V, at its own pace, so this waits
        until wl-copy has handed the text over. Keys typed sooner would land
        before the pasted text.
        """
        exe = shutil.which("wl-copy")
        if not exe or not os.environ.get("WAYLAND_DISPLAY"):
            return False
        data = text.encode("utf-8")
        self._stop_wl_copy()
        try:
            proc = subprocess.Popen([exe, "--foreground", "--type", "text/plain;charset=utf-8"],
                                    stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            proc.stdin.write(data)
            proc.stdin.close()
        except OSError:
            return False
        self._wl_copy = proc
        time.sleep(WL_COPY_SETTLE_S)  # let it take the selection (and any clipboard manager read it)
        if proc.poll() is not None:
            return False
        before = _bytes_written(proc.pid)
        self.key_combo([self.keysym("Control_L"), char_keysym("v")])
        if before is None:
            time.sleep(0.1)
            return True
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            now = _bytes_written(proc.pid)
            if now is None or now - before >= len(data):
                time.sleep(0.01)
                return True
            time.sleep(0.005)
        raise PortalError("The app did not take the pasted text (nothing read the clipboard after Ctrl+V).")

    def _stop_wl_copy(self):
        proc = getattr(self, "_wl_copy", None)
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                proc.kill()
        self._wl_copy = None

    def _paste(self, text, timeout=1.5):
        """Put text on the clipboard through the portal and press Ctrl+V.

        This replaces what the user had on the clipboard. Terminals paste with
        Ctrl+Shift+V instead, so text outside the layout may not reach them.
        """
        data = text.encode("utf-8")
        self.bus.call(PORTAL, PORTAL_PATH, CLIP, "SetSelection", "oa{sv}", (self.session, {"mime_types": Variant("as", TEXT_MIME_TYPES)}))
        self.key_combo([self.keysym("Control_L"), char_keysym("v")])
        served = False
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            wait = 0.15 if served else deadline - time.monotonic()
            message = self.bus.wait_signal(lambda m: m.member == "SelectionTransfer" and m.body and m.body[0] == self.session, wait)
            if message is None:
                break
            _, _mime, serial = message.body
            ok = False
            try:
                (fd,) = self.bus.call(PORTAL, PORTAL_PATH, CLIP, "SelectionWrite", "ou", (self.session, serial))
                try:
                    view = memoryview(data)
                    while view:
                        view = view[os.write(fd, view):]
                    ok = True
                finally:
                    os.close(fd)
            except (DBusError, OSError):
                ok = False
            self.bus.call(PORTAL, PORTAL_PATH, CLIP, "SelectionWriteDone", "oub", (self.session, serial, ok))
            served = served or ok
        if not served:
            raise PortalError("The app did not take the pasted text (the desktop never asked RadSim for the clipboard).")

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
        self._stop_wl_copy()
        if self.session and self._held:
            self.release_all()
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
