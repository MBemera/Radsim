"""Click by name: find on-screen controls through the accessibility tree.

This is RadSim's fast first layer for computer use. The big model names
what it wants ("the Save button") instead of reading pixel positions off
a screenshot, and RadSim finds the control itself:

1. Read the controls that are on screen from AT-SPI, the Linux
   accessibility bus that GTK, Qt, Firefox, Chromium, LibreOffice and
   most desktop apps already fill in. No model runs here, and RadSim
   speaks the D-Bus protocol itself, so nothing new is installed.
2. Pick the control whose name best matches the request (exact, then
   close matches). When more than one fits, a pluggable picker can choose
   (for example a fast decision model such as TypeSafe's Jev); without
   one, RadSim says which ones fit and lets the big model choose.
3. Turn the control's box into a screen point. On X11 the accessibility
   bus gives screen positions. On Wayland apps only know positions inside
   their own window, so RadSim adds the window's position from the
   compositor (Hyprland or Sway). GNOME and KDE do not publish window
   positions, so there click by name works for X11 apps only.

Apps with no accessibility data (games, canvas apps, remote desktops)
still need coordinates from the screenshot.
"""

import difflib
import os
import re
import time
from dataclasses import dataclass

from .compositor_ipc import CompositorInfo, hyprland_request, sway_request
from .dbus_min import ERROR, METHOD_CALL, METHOD_RETURN, Bus, DBusError, socket_path

REGISTRY = "org.a11y.atspi.Registry"
ROOT_PATH = "/org/a11y/atspi/accessible/root"
ACCESSIBLE = "org.a11y.atspi.Accessible"
COMPONENT = "org.a11y.atspi.Component"
PROPERTIES = "org.freedesktop.DBus.Properties"

COORDS_SCREEN = 0
COORDS_WINDOW = 1

STATE_SENSITIVE = 24
STATE_SHOWING = 25
STATE_VISIBLE = 30

# AT-SPI role numbers for things a person clicks or types into.
ROLES = {
    7: "check box", 8: "check menu item", 11: "combo box", 32: "list item", 33: "menu",
    35: "menu item", 37: "tab", 40: "password field", 43: "button", 44: "radio button",
    45: "radio menu item", 51: "slider", 52: "spin button", 56: "table cell", 61: "text",
    62: "toggle button", 79: "entry", 88: "link", 91: "tree item", 129: "menu button",
}
FRAME_ROLES = {23, 16, 69, 2, 19}  # frame, dialog, window, alert, file chooser
ROLE_WORDS = {
    "button": {43, 62, 129}, "checkbox": {7, 8}, "check box": {7, 8}, "check": {7, 8},
    "radio": {44, 45}, "field": {79, 61, 40}, "entry": {79}, "text": {61, 79}, "box": {79, 11},
    "input": {79, 61, 40}, "link": {88}, "tab": {37}, "menu": {33, 35, 8, 45, 129},
    "item": {32, 35, 91}, "slider": {51}, "dropdown": {11}, "combo": {11},
}

MAX_NODES = 6000  # cap the walk on huge pages (a browser tab can have tens of thousands)
CHILD_LIMIT = 400  # skip lists with more children than this (long tables)


class TargetError(LookupError):
    """No control, or more than one, matches the requested name."""

    def __init__(self, message, candidates=()):
        super().__init__(message)
        self.candidates = list(candidates)


@dataclass
class Element:
    name: str
    role: int
    x: int  # screen box, in the backend's input space
    y: int
    width: int
    height: int
    pid: int = 0
    focused_window: bool = False

    @property
    def role_name(self):
        return ROLES.get(self.role, "control")

    def center(self):
        return self.x + self.width // 2, self.y + self.height // 2

    def describe(self):
        return f"{self.role_name} '{self.name}'"


# -- matching ---------------------------------------------------------------------


def normalize(text):
    text = (text or "").replace("_", "").replace("&", "").replace("…", "").replace("...", "")
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", text.lower())).strip()


def _role_hint(target, role):
    """Split 'the Save button' into ('save', {button roles})."""
    wanted = set()
    if role:
        wanted |= ROLE_WORDS.get(normalize(role), set())
    words = normalize(target).split()
    while words and words[0] in ("the", "a", "an"):
        words = words[1:]
    if len(words) > 1 and words[-1] in ROLE_WORDS:
        wanted |= ROLE_WORDS[words[-1]]
        words = words[:-1]
    if len(words) > 2 and " ".join(words[-2:]) in ROLE_WORDS:
        wanted |= ROLE_WORDS[" ".join(words[-2:])]
        words = words[:-2]
    return " ".join(words), wanted


def score(name, wanted):
    """0..1: how well an element's name matches the wanted text."""
    have = normalize(name)
    if not have or not wanted:
        return 0.0
    if have == wanted:
        return 1.0
    if have.replace(" ", "") == wanted.replace(" ", ""):
        return 0.97
    have_words, want_words = set(have.split()), set(wanted.split())
    if want_words <= have_words:
        # "save" in "save as": a good match, but an exact name elsewhere wins.
        return 0.75 + 0.2 * len(want_words) / len(have_words)
    overlap = len(have_words & want_words) / len(have_words | want_words)
    return max(0.6 * overlap, 0.7 * difflib.SequenceMatcher(None, have, wanted).ratio())


def pick(elements, target, role=None, nth=None, picker=None):
    """The element that best matches target. Raises TargetError if unclear."""
    wanted, roles = _role_hint(target, role)
    ranked = []
    for element in elements:
        value = score(element.name, wanted)
        if roles:
            value += 0.04 if element.role in roles else -0.15
        if element.focused_window:
            value += 0.01
        ranked.append((value, element))
    ranked.sort(key=lambda pair: -pair[0])
    good = [(value, element) for value, element in ranked if value >= 0.72]
    if not good:
        near = [element for value, element in ranked[:5] if value > 0.3]
        raise TargetError(f"No control on screen is called {target!r}", near)
    best = good[0][0]
    tied = [element for value, element in good if best - value < 0.03]
    if nth is not None:
        if not 1 <= nth <= len(tied):
            raise TargetError(f"Asked for match {nth} of {target!r}, but {len(tied)} match", tied)
        return sorted(tied, key=lambda e: (e.y, e.x))[nth - 1]
    if len(tied) == 1:
        return tied[0]
    focused = [element for element in tied if element.focused_window]
    if len(focused) == 1:
        return focused[0]
    if picker is not None:
        chosen = picker(target, tied)
        if chosen is not None:
            return chosen
    raise TargetError(f"{len(tied)} controls match {target!r}; say which (nth, from the top) or click by position", tied)


# -- reading the accessibility bus ------------------------------------------------


class AccessibilityTree:
    """A connection to the AT-SPI bus that lists the controls on screen."""

    def __init__(self, session_bus=None, compositor=None):
        session = session_bus or Bus()
        try:
            (address,) = session.call("org.a11y.Bus", "/org/a11y/bus", "org.a11y.Bus", "GetAddress", timeout=2.0)
        finally:
            if session_bus is None:
                session.close()
        self.bus = Bus(socket_path(address))
        self.compositor = compositor if compositor is not None else CompositorInfo()
        self.wayland = bool(os.environ.get("WAYLAND_DISPLAY"))
        self.last_walk_ms = 0.0
        self.last_nodes = 0

    def close(self):
        self.bus.close()

    # One round trip for many calls: send them all, then read the replies.
    def _call_many(self, calls, timeout=2.0):
        serials = []
        for destination, path, interface, member, signature, args in calls:
            serials.append(self.bus.send(METHOD_CALL, path, interface, member, destination, signature, args))
        wanted = {serial: index for index, serial in enumerate(serials)}
        results = [None] * len(calls)
        left = len(calls)
        deadline = time.monotonic() + timeout
        while left:
            message = self.bus._receive(deadline)
            if message is None:
                break  # a hung app: treat what is missing as unknown
            index = wanted.get(getattr(message, "reply_serial", None))
            if index is None or message.type not in (METHOD_RETURN, ERROR):
                continue  # signals and stray replies are of no use here
            results[index] = message.body if message.type == METHOD_RETURN else None
            left -= 1
        return results

    def apps(self):
        (children,) = self.bus.call(REGISTRY, ROOT_PATH, ACCESSIBLE, "GetChildren", timeout=2.0)
        pids = self._call_many(
            [("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "GetConnectionUnixProcessID", "s", (name,)) for name, _ in children]
        )
        return [(name, path, (pid or [0])[0]) for (name, path), pid in zip(children, pids, strict=True)]

    def elements(self, only_pid=None):
        """Every named, showing control, with screen boxes."""
        started = time.perf_counter()
        windows = self._compositor_windows() if self.wayland else []
        focused_pid = next((w["pid"] for w in windows if w.get("focused")), None)
        found = []
        nodes = 0
        for name, path, pid in self.apps():
            if only_pid is not None and pid != only_pid:
                continue
            app_found, count = self._walk_app(name, path, pid, windows, focused_pid)
            found.extend(app_found)
            nodes += count
        self.last_walk_ms = (time.perf_counter() - started) * 1000
        self.last_nodes = nodes
        return found

    def _walk_app(self, bus_name, root, pid, windows, focused_pid):
        # X11 apps (also through Xwayland) know their screen position.
        on_x = not self.wayland or any(w["pid"] == pid and w["xwayland"] for w in windows)
        found, frames = [], []
        level = [(root, None)]  # (path, frame path it belongs to)
        nodes = 0
        while level and nodes < MAX_NODES:
            nodes += len(level)
            calls = []
            for path, _ in level:
                calls.append((bus_name, path, ACCESSIBLE, "GetChildren", "", ()))
                calls.append((bus_name, path, ACCESSIBLE, "GetRole", "", ()))
                calls.append((bus_name, path, ACCESSIBLE, "GetState", "", ()))
                calls.append((bus_name, path, PROPERTIES, "Get", "ss", (ACCESSIBLE, "Name")))
            replies = self._call_many(calls)
            next_level = []
            controls = []
            for index, (path, frame) in enumerate(level):
                children, role, state, name = replies[4 * index: 4 * index + 4]
                role = role[0] if role else 0
                bits = state[0] if state else [0, 0]
                showing = bool(bits[0] & (1 << STATE_SHOWING)) if bits else False
                if path == root:
                    showing = True
                if not showing:
                    continue  # hidden: skip it and everything under it
                if role in FRAME_ROLES:
                    frame = path
                    frames.append(path)
                text = name[0].value if name and hasattr(name[0], "value") else (name[0] if name else "")
                if role in ROLES and isinstance(text, str) and text.strip():
                    controls.append((path, frame, role, text.strip(), bool(bits[0] & (1 << STATE_SENSITIVE))))
                kids = children[0] if children else []
                if len(kids) <= CHILD_LIMIT:
                    next_level.extend((child_path, frame) for _, child_path in kids)
            found.extend(self._place(bus_name, controls, pid, windows, focused_pid, on_x))
            level = next_level
        return found, nodes

    def _place(self, bus_name, controls, pid, windows, focused_pid, on_x):
        """Screen boxes for controls (one batched round trip)."""
        if not controls:
            return []
        coords = COORDS_SCREEN if on_x else COORDS_WINDOW
        calls = [(bus_name, path, COMPONENT, "GetExtents", "u", (coords,)) for path, *_ in controls]
        frame_paths = sorted({frame for _, frame, *_ in controls if frame})
        calls += [(bus_name, frame, COMPONENT, "GetExtents", "u", (COORDS_WINDOW,)) for frame in frame_paths]
        replies = self._call_many(calls)
        frame_size = {frame: (replies[len(controls) + i] or [(0, 0, 0, 0)])[0] for i, frame in enumerate(frame_paths)}
        placed = []
        for (_path, frame, role, text, sensitive), reply in zip(controls, replies, strict=False):  # replies also hold frame sizes
            if not reply or not sensitive:
                continue
            x, y, w, h = reply[0]
            if w <= 0 or h <= 0:
                continue
            if not on_x:
                origin = self._window_origin(pid, frame_size.get(frame), windows)
                if origin is None:
                    continue  # no way to know where this window is
                x, y = x + origin[0], y + origin[1]
            placed.append(Element(text, role, x, y, w, h, pid, focused_window=(pid == focused_pid)))
        return placed

    # -- where windows are (Wayland) -------------------------------------------------

    def _compositor_windows(self):
        kind = getattr(self.compositor, "kind", None)
        try:
            if kind == "hyprland":
                return [
                    {"pid": c.get("pid"), "x": c["at"][0], "y": c["at"][1], "width": c["size"][0], "height": c["size"][1],
                     "xwayland": bool(c.get("xwayland")), "focused": c.get("focusHistoryID") == 0}
                    for c in hyprland_request("j/clients") or [] if c.get("mapped", True) and not c.get("hidden")
                ]
            if kind == "sway":
                windows = []

                def walk(node):
                    if node.get("pid") and node.get("visible", True):
                        rect, inner = node["rect"], node.get("window_rect") or {"x": 0, "y": 0}
                        windows.append({
                            "pid": node["pid"], "x": rect["x"] + inner["x"], "y": rect["y"] + inner["y"],
                            "width": inner.get("width", rect["width"]), "height": inner.get("height", rect["height"]),
                            "xwayland": node.get("shell") == "xwayland", "focused": bool(node.get("focused")),
                        })
                    for child in node.get("nodes", []) + node.get("floating_nodes", []):
                        walk(child)

                walk(sway_request(4) or {})
                return windows
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return []

    def _window_origin(self, pid, frame_box, windows):
        mine = [w for w in windows if w["pid"] == pid]
        if not mine:
            return None
        if frame_box is not None and len(mine) > 1:
            fw, fh = frame_box[2], frame_box[3]
            mine.sort(key=lambda w: abs(w["width"] - fw) + abs(w["height"] - fh))
        window = mine[0]
        dx = dy = 0
        if frame_box is not None and frame_box[2] > window["width"]:
            # Client-side decorations: the app's own coordinates include its
            # drop shadow, which the compositor leaves out. Assume an even
            # margin (GTK's is within a few pixels of even).
            dx = (frame_box[2] - window["width"]) // 2
            dy = (frame_box[3] - window["height"]) // 2
        return window["x"] - dx, window["y"] - dy


class TargetFinder:
    """Session helper: resolve 'click the Save button' to a screen point.

    Keeps the last list of controls until the live view sees the screen
    change, so a burst of clicks costs one walk.
    """

    def __init__(self, tree=None, picker=None, max_age_s=0.5):
        self._tree = tree
        self.picker = picker
        self.max_age_s = max_age_s
        self._cache = None  # (key, time, elements)
        self.available = None

    def tree(self):
        if self._tree is None:
            self._tree = AccessibilityTree()
        return self._tree

    def elements(self, screen_key=None):
        now = time.monotonic()
        if self._cache is not None:
            key, when, elements = self._cache
            if key == screen_key and (screen_key is not None or now - when < self.max_age_s):
                return elements
        elements = self.tree().elements()
        self._cache = (screen_key, now, elements)
        return elements

    def forget(self):
        self._cache = None

    def find(self, target, role=None, nth=None, screen_key=None):
        try:
            elements = self.elements(screen_key)
        except (OSError, DBusError) as error:
            self.available = False
            raise TargetError(f"Clicking by name needs the accessibility bus (AT-SPI), which is not reachable: {error}") from error
        self.available = True
        try:
            return pick(elements, target, role, nth, self.picker)
        except TargetError:
            if screen_key is None or self._cache is None:
                raise
            # The list may be older than the screen: read it again once.
            self.forget()
            return pick(self.elements(None), target, role, nth, self.picker)

    def close(self):
        if self._tree is not None:
            self._tree.close()
            self._tree = None
