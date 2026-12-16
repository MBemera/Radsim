"""Notes on the screen: text, labels, counters, boxes and strokes.

Skydive writes on top of the user's screen: a score list, live captions
next to a speaker, a word counter beside each head, play-by-play notes,
a drawn mustache. RadSim does the same with a see-through layer that
sits above every window and never takes a click, so the user (and
RadSim) keep using the apps under it.

* NoteBoard keeps the notes by id. A note with an id that is already on
  the board replaces it, which is how counters and captions update.
* Painter draws the board with cairo, called through ctypes, so no
  Python package is needed. libcairo is on every Linux desktop.
* WaylandOverlay shows it as a wlr layer-shell surface on the overlay
  layer with an empty input region (Hyprland, Sway, KDE, river, ...).
* X11Overlay shows it as an override-redirect window with an empty
  input shape (X11 sessions, and GNOME through XWayland).

Coordinates are screen pixels, the same space the screen backend uses.
"""

import ctypes
import ctypes.util
import math
import mmap
import os
import threading
import time
from dataclasses import dataclass, field

MAX_NOTES = 64
MAX_NOTE_TEXT = 600
MAX_POINTS = 400
COLORS = {
    "yellow": (1.0, 0.84, 0.0),
    "red": (1.0, 0.25, 0.25),
    "green": (0.2, 0.85, 0.35),
    "blue": (0.3, 0.6, 1.0),
    "cyan": (0.2, 0.9, 0.95),
    "orange": (1.0, 0.6, 0.1),
    "pink": (1.0, 0.45, 0.75),
    "purple": (0.7, 0.45, 1.0),
    "white": (1.0, 1.0, 1.0),
    "black": (0.0, 0.0, 0.0),
}
SIZES = {"small": 15, "normal": 21, "large": 32}  # text px on a 1080-pixel-high screen


class OverlayUnavailable(RuntimeError):
    """Notes cannot be shown on this desktop."""


@dataclass
class Note:
    id: str
    text: str = ""
    x: int | None = None  # top-left of a text note, screen pixels
    y: int | None = None
    points: list = field(default_factory=list)  # a stroke, screen pixels
    box: tuple | None = None  # (x1, y1, x2, y2), screen pixels
    color: str = "yellow"
    size: str = "normal"
    until: float | None = None  # time.monotonic() when it goes away

    def expired(self, now):
        return self.until is not None and now >= self.until


def note_area(note, screen_w=None, screen_h=None):
    """A generous (left, top, right, bottom) box around where a note is drawn.

    RadSim leaves its own notes out when it checks whether the screen
    changed, so drawing a note never blocks the next click or wakes watch
    mode. It errs large: a few spare pixels cost nothing.
    """
    boxes = []
    if note.box is not None:
        x1, y1, x2, y2 = note.box
        boxes.append((min(x1, x2) - 12, min(y1, y2) - 12, max(x1, x2) + 12, max(y1, y2) + 12))
    if note.points:
        xs = [p[0] for p in note.points]
        ys = [p[1] for p in note.points]
        boxes.append((min(xs) - 14, min(ys) - 14, max(xs) + 14, max(ys) + 14))
    if note.text:
        scale = max(0.75, (screen_h or 1080) / 1080)
        size = SIZES.get(note.size, SIZES["normal"]) * scale
        max_w = min((screen_w or 1920) * 0.45, size * 28)
        text_w = len(note.text) * size * 0.62
        lines = max(1, -(-int(text_w) // max(1, int(max_w))))
        box_w = min(text_w, max_w) + size * 1.4
        box_h = lines * size * 1.35 + size * 1.2
        x = note.x or 0
        y = note.y or 0
        if screen_w and screen_h:
            x = max(0, min(screen_w - box_w, x))
            y = max(0, min(screen_h - box_h, y))
        boxes.append((x - 10, y - 10, x + box_w + 10, y + box_h + 10))
    if not boxes:
        return None
    return (
        int(min(b[0] for b in boxes)), int(min(b[1] for b in boxes)),
        int(max(b[2] for b in boxes)) + 1, int(max(b[3] for b in boxes)) + 1,
    )


class NoteBoard:
    """The notes on screen now. Thread safe."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.notes = {}
        self.version = 0
        self._lock = threading.Lock()

    def set(self, note):
        with self._lock:
            if note.id not in self.notes and len(self.notes) >= MAX_NOTES:
                oldest = next(iter(self.notes))
                del self.notes[oldest]
            self.notes.pop(note.id, None)
            self.notes[note.id] = note  # newest last, so it is drawn on top
            self.version += 1

    def remove(self, ids=None):
        """Remove the given ids, or every note when ids is None."""
        with self._lock:
            before = len(self.notes)
            if ids is None:
                self.notes.clear()
            else:
                for note_id in ids:
                    self.notes.pop(note_id, None)
            if len(self.notes) != before:
                self.version += 1
            return before - len(self.notes)

    def timed_areas(self, screen_w=None, screen_h=None):
        """Where notes that will go away by themselves are drawn."""
        return [note_area(n, screen_w, screen_h) for n in list(self.notes.values()) if n.until is not None]

    def live(self):
        """Notes still on screen. Drops expired ones."""
        now = self.clock()
        with self._lock:
            gone = [key for key, note in self.notes.items() if note.expired(now)]
            for key in gone:
                del self.notes[key]
            if gone:
                self.version += 1
            return list(self.notes.values())

    def next_expiry(self):
        with self._lock:
            times = [note.until for note in self.notes.values() if note.until is not None]
        return min(times) if times else None

    def summary(self):
        """Short text for the model: which notes are up."""
        return [
            {"id": note.id, "text": note.text[:60]} if note.text else {"id": note.id}
            for note in self.live()
        ]


# --- cairo through ctypes ---------------------------------------------------------

class _TextExtents(ctypes.Structure):
    _fields_ = [(name, ctypes.c_double) for name in ("x_bearing", "y_bearing", "width", "height", "x_advance", "y_advance")]


class _FontExtents(ctypes.Structure):
    _fields_ = [(name, ctypes.c_double) for name in ("ascent", "descent", "height", "max_x_advance", "max_y_advance")]


_cairo = None


def cairo_library():
    """Load libcairo once. Raises OverlayUnavailable without it."""
    global _cairo
    if _cairo is not None:
        return _cairo
    names = [ctypes.util.find_library("cairo"), "libcairo.so.2", "libcairo.2.dylib", "/opt/homebrew/lib/libcairo.2.dylib"]
    for name in names:
        if not name:
            continue
        try:
            lib = ctypes.CDLL(name)
            break
        except OSError:
            continue
    else:
        raise OverlayUnavailable("Notes need libcairo (it comes with every Linux desktop; on a Mac: brew install cairo)")
    p, d, i, c = ctypes.c_void_p, ctypes.c_double, ctypes.c_int, ctypes.c_char_p
    signatures = {
        "cairo_image_surface_create": (p, [i, i, i]),
        "cairo_image_surface_create_for_data": (p, [p, i, i, i, i]),
        "cairo_surface_destroy": (None, [p]),
        "cairo_surface_flush": (None, [p]),
        "cairo_create": (p, [p]),
        "cairo_destroy": (None, [p]),
        "cairo_set_operator": (None, [p, i]),
        "cairo_paint": (None, [p]),
        "cairo_set_source_rgba": (None, [p, d, d, d, d]),
        "cairo_select_font_face": (None, [p, c, i, i]),
        "cairo_set_font_size": (None, [p, d]),
        "cairo_text_extents": (None, [p, c, ctypes.POINTER(_TextExtents)]),
        "cairo_font_extents": (None, [p, ctypes.POINTER(_FontExtents)]),
        "cairo_move_to": (None, [p, d, d]),
        "cairo_line_to": (None, [p, d, d]),
        "cairo_arc": (None, [p, d, d, d, d, d]),
        "cairo_new_path": (None, [p]),
        "cairo_new_sub_path": (None, [p]),
        "cairo_close_path": (None, [p]),
        "cairo_rectangle": (None, [p, d, d, d, d]),
        "cairo_fill": (None, [p]),
        "cairo_stroke": (None, [p]),
        "cairo_set_line_width": (None, [p, d]),
        "cairo_set_line_cap": (None, [p, i]),
        "cairo_set_line_join": (None, [p, i]),
        "cairo_show_text": (None, [p, c]),
        "cairo_save": (None, [p]),
        "cairo_restore": (None, [p]),
        "cairo_scale": (None, [p, d, d]),
    }
    for name, (restype, argtypes) in signatures.items():
        function = getattr(lib, name)
        function.restype = restype
        function.argtypes = argtypes
    _cairo = lib
    return lib


FORMAT_ARGB32 = 0
OPERATOR_CLEAR = 0
OPERATOR_OVER = 2
LINE_ROUND = 1


class Painter:
    """Draws a NoteBoard into a premultiplied ARGB32 buffer (BGRA bytes on
    little-endian), the format of both wl_shm ARGB8888 and 32-bit X visuals."""

    def __init__(self, width, height, scale=1.0):
        self.lib = cairo_library()
        self.width, self.height = width, height
        self.scale = scale  # buffer pixels per screen pixel
        self.stride = width * 4
        self.text_scale = max(0.75, height / scale / 1080)

    def paint(self, notes, memory):
        """Draw notes into memory (a writable buffer of stride * height)."""
        lib = self.lib
        address = ctypes.addressof(ctypes.c_char.from_buffer(memory))
        surface = lib.cairo_image_surface_create_for_data(address, FORMAT_ARGB32, self.width, self.height, self.stride)
        cr = lib.cairo_create(surface)
        try:
            lib.cairo_set_operator(cr, OPERATOR_CLEAR)
            lib.cairo_paint(cr)
            lib.cairo_set_operator(cr, OPERATOR_OVER)
            lib.cairo_scale(cr, self.scale, self.scale)
            for note in notes:
                if note.box:
                    self._box(cr, note)
                if note.points:
                    self._stroke(cr, note)
                if note.text:
                    self._text(cr, note)
        finally:
            lib.cairo_destroy(cr)
            lib.cairo_surface_flush(surface)
            lib.cairo_surface_destroy(surface)

    def _rgb(self, note):
        return COLORS.get(note.color, COLORS["yellow"])

    def _line_width(self, note):
        return {"small": 2.0, "normal": 4.0, "large": 7.0}.get(note.size, 4.0) * self.text_scale

    def _box(self, cr, note):
        lib = self.lib
        r, g, b = self._rgb(note)
        x1, y1, x2, y2 = note.box
        lib.cairo_set_source_rgba(cr, r, g, b, 0.95)
        lib.cairo_set_line_width(cr, self._line_width(note))
        lib.cairo_rectangle(cr, min(x1, x2), min(y1, y2), abs(x2 - x1), abs(y2 - y1))
        lib.cairo_stroke(cr)

    def _stroke(self, cr, note):
        lib = self.lib
        r, g, b = self._rgb(note)
        lib.cairo_set_source_rgba(cr, r, g, b, 0.95)
        lib.cairo_set_line_width(cr, self._line_width(note))
        lib.cairo_set_line_cap(cr, LINE_ROUND)
        lib.cairo_set_line_join(cr, LINE_ROUND)
        lib.cairo_new_path(cr)
        first, *rest = note.points
        lib.cairo_move_to(cr, *first)
        for point in rest:
            lib.cairo_line_to(cr, *point)
        lib.cairo_stroke(cr)

    def _wrap(self, cr, text, max_width):
        lib = self.lib
        extents = _TextExtents()
        lines = []
        for paragraph in text.split("\n"):
            line = ""
            for word in paragraph.split(" "):
                trial = f"{line} {word}" if line else word
                lib.cairo_text_extents(cr, trial.encode(), ctypes.byref(extents))
                if extents.x_advance > max_width and line:
                    lines.append(line)
                    line = word
                else:
                    line = trial
            lines.append(line)
        widths = []
        for line in lines:
            lib.cairo_text_extents(cr, line.encode(), ctypes.byref(extents))
            widths.append(extents.x_advance)
        return lines, widths

    def _text(self, cr, note):
        lib = self.lib
        screen_w, screen_h = self.width / self.scale, self.height / self.scale
        size = SIZES.get(note.size, SIZES["normal"]) * self.text_scale
        lib.cairo_select_font_face(cr, b"sans-serif", 0, 1)
        lib.cairo_set_font_size(cr, size)
        font = _FontExtents()
        lib.cairo_font_extents(cr, ctypes.byref(font))
        pad = size * 0.45
        lines, widths = self._wrap(cr, note.text, min(screen_w * 0.45, size * 28))
        box_w = max(widths or [0]) + pad * 2 + size * 0.25
        box_h = font.height * len(lines) + pad * 2
        x = 0 if note.x is None else note.x
        y = 0 if note.y is None else note.y
        x = max(0, min(screen_w - box_w, x))
        y = max(0, min(screen_h - box_h, y))
        # Dark see-through card with a coloured edge, so text reads on any
        # background.
        lib.cairo_set_source_rgba(cr, 0.05, 0.05, 0.08, 0.78)
        _rounded(lib, cr, x, y, box_w, box_h, size * 0.35)
        lib.cairo_fill(cr)
        r, g, b = self._rgb(note)
        lib.cairo_set_source_rgba(cr, r, g, b, 1.0)
        lib.cairo_rectangle(cr, x, y + size * 0.2, size * 0.18, box_h - size * 0.4)
        lib.cairo_fill(cr)
        lib.cairo_set_source_rgba(cr, 1.0, 1.0, 1.0, 1.0)
        baseline = y + pad + font.ascent
        for line in lines:
            lib.cairo_move_to(cr, x + pad + size * 0.25, baseline)
            lib.cairo_show_text(cr, line.encode())
            baseline += font.height


def _rounded(lib, cr, x, y, w, h, r):
    lib.cairo_new_sub_path(cr)
    lib.cairo_arc(cr, x + w - r, y + r, r, -math.pi / 2, 0)
    lib.cairo_arc(cr, x + w - r, y + h - r, r, 0, math.pi / 2)
    lib.cairo_arc(cr, x + r, y + h - r, r, math.pi / 2, math.pi)
    lib.cairo_arc(cr, x + r, y + r, r, math.pi, 3 * math.pi / 2)
    lib.cairo_close_path(cr)


# --- the base the two desktops share ------------------------------------------------

class _Overlay:
    """Shows a NoteBoard. Subclasses put pixels on screen in present()."""

    name = "overlay"

    def __init__(self):
        self.board = NoteBoard()
        self.shown_version = -1
        self.last_paint_ms = None
        self._lock = threading.Lock()
        self._timer = None

    def set(self, note):
        self.board.set(note)
        self.refresh()

    def remove(self, ids=None):
        count = self.board.remove(ids)
        self.refresh()
        return count

    def refresh(self):
        """Redraw if the board changed. Cheap when nothing changed."""
        with self._lock:
            notes = self.board.live()
            if self.board.version == self.shown_version:
                return
            started = time.perf_counter()
            self.present(notes)
            self.shown_version = self.board.version
            self.last_paint_ms = round((time.perf_counter() - started) * 1000, 2)
            self._arm_expiry()

    def _arm_expiry(self):
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        when = self.board.next_expiry()
        if when is None:
            return
        self._timer = threading.Timer(max(0.0, when - time.monotonic()) + 0.01, self.refresh)
        self._timer.daemon = True
        self._timer.start()

    def present(self, notes):
        raise NotImplementedError

    def close(self):
        if self._timer is not None:
            self._timer.cancel()


# --- Wayland: wlr layer shell ----------------------------------------------------------

LAYER_OVERLAY = 3
ANCHOR_ALL = 1 | 2 | 4 | 8
ARGB8888 = 0


class WaylandOverlay(_Overlay):
    name = "wayland-layer-shell"

    def __init__(self, output_name=None):
        super().__init__()
        from .wire import Connection, WaylandError

        self.conn = conn = Connection()
        missing = [i for i in ("wl_compositor", "wl_shm", "zwlr_layer_shell_v1") if i not in conn.globals]
        if missing:
            conn.close()
            raise OverlayUnavailable(
                "This Wayland desktop has no layer shell (" + ", ".join(missing) + "). "
                "Hyprland, Sway and KDE have it; on GNOME RadSim uses an XWayland window instead."
            )
        cairo_library()
        self.compositor, _ = conn.bind("wl_compositor", 4)
        self.shm, _ = conn.bind("wl_shm", 1)
        self.shell, _ = conn.bind("zwlr_layer_shell_v1", 1)
        self.outputs = {}
        for global_name, _version in conn.globals.get("wl_output", []):
            object_id, _ = conn.bind("wl_output", 4, name=global_name)
            record = {"id": object_id, "name": None, "scale": 1, "size": None}
            self.outputs[object_id] = record
            conn.handlers[object_id] = _output_events(record)
        conn.roundtrip()
        wanted = output_name or os.environ.get("RADSIM_COMPUTER_OUTPUT")
        chosen = next((o for o in self.outputs.values() if wanted and o["name"] == wanted), None)
        if chosen is None and wanted is None:
            from .wayland import CompositorInfo

            focused = CompositorInfo().focused_output()
            chosen = next((o for o in self.outputs.values() if focused and o["name"] == focused), None)
        self.output = chosen or (next(iter(self.outputs.values())) if self.outputs else None)

        self.surface = conn.new("wl_surface")
        conn.send(self.compositor, "wl_compositor", "create_surface", "n", self.surface)
        # An empty input region: every click and key goes to the window below.
        region = conn.new("wl_region")
        conn.send(self.compositor, "wl_compositor", "create_region", "n", region)
        conn.send(self.surface, "wl_surface", "set_input_region", "o", region)
        conn.send(region, "wl_region", "destroy")
        self.layer = conn.new("zwlr_layer_surface_v1")
        conn.send(self.shell, "zwlr_layer_shell_v1", "get_layer_surface", "noous",
                  self.layer, self.surface, self.output["id"] if self.output else 0, LAYER_OVERLAY, "radsim-notes")
        conn.send(self.layer, "zwlr_layer_surface_v1", "set_anchor", "u", ANCHOR_ALL)
        conn.send(self.layer, "zwlr_layer_surface_v1", "set_exclusive_zone", "i", -1)
        conn.send(self.layer, "zwlr_layer_surface_v1", "set_keyboard_interactivity", "u", 0)
        self.configured = None
        self.closed = False
        conn.handlers[self.layer] = self._layer_events
        conn.send(self.surface, "wl_surface", "commit")
        if not conn.wait_for(lambda: self.configured is not None or self.closed, 3.0):
            raise WaylandError("The compositor did not place the notes layer")
        self.buffers = []  # [buffer id, mmap, busy]
        self.painter = None

    def _layer_events(self, event, args):
        if event == "configure":
            serial, width, height = args
            self.conn.send(self.layer, "zwlr_layer_surface_v1", "ack_configure", "u", serial)
            self.configured = (width, height)
        elif event == "closed":
            self.closed = True

    def _sizes(self):
        width, height = self.configured
        scale = max(1, int((self.output or {}).get("scale") or 1))
        if self.output and self.output.get("size"):
            # The output's real pixel size; screen coordinates are in it.
            physical_w, physical_h = self.output["size"]
        else:
            physical_w, physical_h = width * scale, height * scale
        return width, height, scale, physical_w, physical_h

    def _buffer(self, buffer_w, buffer_h):
        for entry in self.buffers:
            if not entry[2] and entry[3] == (buffer_w, buffer_h):
                return entry
        if len(self.buffers) >= 2:
            # Both busy or the size changed: wait briefly for a release.
            self.conn.wait_for(lambda: any(not e[2] for e in self.buffers), 0.05)
            free = [e for e in self.buffers if not e[2] and e[3] == (buffer_w, buffer_h)]
            if free:
                return free[0]
            stale = next((e for e in self.buffers if not e[2]), self.buffers[0])
            self.conn.send(stale[0], "wl_buffer", "destroy")
            stale[1].close()
            self.buffers.remove(stale)
        stride = buffer_w * 4
        size = stride * buffer_h
        fd = os.memfd_create("radsim-notes", os.MFD_CLOEXEC)
        os.ftruncate(fd, size)
        memory = mmap.mmap(fd, size)
        pool = self.conn.new("wl_shm_pool")
        self.conn.send(self.shm, "wl_shm", "create_pool", "nhi", pool, fd, size)
        buffer = self.conn.new("wl_buffer")
        self.conn.send(pool, "wl_shm_pool", "create_buffer", "niiiiu", buffer, 0, buffer_w, buffer_h, stride, ARGB8888)
        self.conn.send(pool, "wl_shm_pool", "destroy")
        os.close(fd)
        entry = [buffer, memory, False, (buffer_w, buffer_h)]
        self.conn.handlers[buffer] = lambda event, args, e=entry: e.__setitem__(2, False) if event == "release" else None
        self.buffers.append(entry)
        return entry

    def present(self, notes):
        conn = self.conn
        while conn.dispatch(0):
            pass
        if self.closed:
            raise OverlayUnavailable("The compositor closed the notes layer")
        width, height, scale, physical_w, physical_h = self._sizes()
        buffer_w, buffer_h = width * scale, height * scale
        entry = self._buffer(buffer_w, buffer_h)
        if self.painter is None or (self.painter.width, self.painter.height) != (buffer_w, buffer_h):
            self.painter = Painter(buffer_w, buffer_h, scale=buffer_w / physical_w)
        self.painter.paint(notes, entry[1])
        entry[2] = True
        conn.send(self.surface, "wl_surface", "set_buffer_scale", "i", scale)
        conn.send(self.surface, "wl_surface", "attach", "oii", entry[0], 0, 0)
        conn.send(self.surface, "wl_surface", "damage_buffer", "iiii", 0, 0, buffer_w, buffer_h)
        conn.send(self.surface, "wl_surface", "commit")
        conn.roundtrip(2.0)

    def close(self):
        super().close()
        try:
            self.conn.send(self.layer, "zwlr_layer_surface_v1", "destroy")
            self.conn.send(self.surface, "wl_surface", "destroy")
            self.conn.roundtrip(1.0)
        except Exception:
            pass
        for entry in self.buffers:
            entry[1].close()
        self.conn.close()


def _output_events(record):
    def handle(event, args):
        if event == "name":
            record["name"] = args[0]
        elif event == "scale":
            record["scale"] = args[0]
        elif event == "mode" and args[0] & 1:
            record["size"] = (args[1], args[2])
    return handle


# --- X11 (and GNOME through XWayland) ---------------------------------------------------

class _XVisualInfo(ctypes.Structure):
    _fields_ = [
        ("visual", ctypes.c_void_p), ("visualid", ctypes.c_ulong), ("screen", ctypes.c_int),
        ("depth", ctypes.c_int), ("c_class", ctypes.c_int), ("red_mask", ctypes.c_ulong),
        ("green_mask", ctypes.c_ulong), ("blue_mask", ctypes.c_ulong), ("colormap_size", ctypes.c_int),
        ("bits_per_rgb", ctypes.c_int),
    ]


class _XSetWindowAttributes(ctypes.Structure):
    _fields_ = [
        ("background_pixmap", ctypes.c_ulong), ("background_pixel", ctypes.c_ulong),
        ("border_pixmap", ctypes.c_ulong), ("border_pixel", ctypes.c_ulong), ("bit_gravity", ctypes.c_int),
        ("win_gravity", ctypes.c_int), ("backing_store", ctypes.c_int), ("backing_planes", ctypes.c_ulong),
        ("backing_pixel", ctypes.c_ulong), ("save_under", ctypes.c_int), ("event_mask", ctypes.c_long),
        ("do_not_propagate_mask", ctypes.c_long), ("override_redirect", ctypes.c_int),
        ("colormap", ctypes.c_ulong), ("cursor", ctypes.c_ulong),
    ]


TRUE_COLOR = 4
CW_BACK_PIXEL, CW_BORDER_PIXEL, CW_OVERRIDE_REDIRECT, CW_COLORMAP = 1 << 1, 1 << 3, 1 << 9, 1 << 13
SHAPE_INPUT, SHAPE_SET = 2, 0


class X11Overlay(_Overlay):
    name = "x11-overlay-window"

    def __init__(self):
        super().__init__()
        self.lib = cairo_library()
        x11_name = ctypes.util.find_library("X11")
        ext_name = ctypes.util.find_library("Xext")
        if not x11_name or not ext_name:
            raise OverlayUnavailable("Notes on X11 need libX11 and libXext")
        x = self.x = ctypes.CDLL(x11_name)
        ext = ctypes.CDLL(ext_name)
        x.XOpenDisplay.restype = ctypes.c_void_p
        x.XOpenDisplay.argtypes = [ctypes.c_char_p]
        self.dpy = x.XOpenDisplay(None)
        if not self.dpy:
            raise OverlayUnavailable("Cannot open the X display for notes")
        p, ul, i = ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int
        x.XDefaultScreen.argtypes = [p]
        x.XRootWindow.restype = ul
        x.XRootWindow.argtypes = [p, i]
        x.XDisplayWidth.argtypes = [p, i]
        x.XDisplayHeight.argtypes = [p, i]
        x.XMatchVisualInfo.argtypes = [p, i, i, i, ctypes.POINTER(_XVisualInfo)]
        x.XCreateColormap.restype = ul
        x.XCreateColormap.argtypes = [p, ul, p, i]
        x.XCreateWindow.restype = ul
        x.XCreateWindow.argtypes = [p, ul, i, i, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, i, ctypes.c_uint, p, ul,
                                    ctypes.POINTER(_XSetWindowAttributes)]
        x.XMapRaised.argtypes = [p, ul]
        x.XRaiseWindow.argtypes = [p, ul]
        x.XFlush.argtypes = [p]
        x.XSync.argtypes = [p, i]
        x.XStoreName.argtypes = [p, ul, ctypes.c_char_p]
        x.XCreateGC.restype = p
        x.XCreateGC.argtypes = [p, ul, ul, p]
        x.XCreateImage.restype = p
        x.XCreateImage.argtypes = [p, p, ctypes.c_uint, i, i, p, ctypes.c_uint, ctypes.c_uint, i, i]
        x.XPutImage.argtypes = [p, ul, p, p, i, i, i, i, ctypes.c_uint, ctypes.c_uint]
        x.XDestroyWindow.argtypes = [p, ul]
        x.XCloseDisplay.argtypes = [p]
        ext.XShapeCombineRectangles.argtypes = [p, ul, i, i, i, p, i, i, i]
        screen = x.XDefaultScreen(self.dpy)
        self.width, self.height = x.XDisplayWidth(self.dpy, screen), x.XDisplayHeight(self.dpy, screen)
        info = _XVisualInfo()
        if not x.XMatchVisualInfo(self.dpy, screen, 32, TRUE_COLOR, ctypes.byref(info)):
            raise OverlayUnavailable("This X server has no 32-bit visual, so notes cannot be see-through")
        root = x.XRootWindow(self.dpy, screen)
        attrs = _XSetWindowAttributes()
        attrs.colormap = x.XCreateColormap(self.dpy, root, info.visual, 0)
        attrs.override_redirect = 1
        attrs.background_pixel = 0
        attrs.border_pixel = 0
        self.window = x.XCreateWindow(
            self.dpy, root, 0, 0, self.width, self.height, 0, 32, 1, info.visual,
            CW_COLORMAP | CW_OVERRIDE_REDIRECT | CW_BACK_PIXEL | CW_BORDER_PIXEL, ctypes.byref(attrs),
        )
        x.XStoreName(self.dpy, self.window, b"radsim-notes")
        # Empty input shape: clicks go through to the windows below.
        ext.XShapeCombineRectangles(self.dpy, self.window, SHAPE_INPUT, 0, 0, None, 0, SHAPE_SET, 0)
        x.XMapRaised(self.dpy, self.window)
        self.gc = x.XCreateGC(self.dpy, self.window, 0, None)
        self.memory = bytearray(self.width * self.height * 4)
        self._raw = (ctypes.c_char * len(self.memory)).from_buffer(self.memory)
        # ZPixmap = 2, 32 bits per pixel; the image borrows our buffer.
        self.image = x.XCreateImage(self.dpy, info.visual, 32, 2, 0, ctypes.addressof(self._raw),
                                    self.width, self.height, 32, self.width * 4)
        self.painter = Painter(self.width, self.height)
        x.XSync(self.dpy, 0)

    def present(self, notes):
        self.painter.paint(notes, self.memory)
        self.x.XPutImage(self.dpy, self.window, self.gc, self.image, 0, 0, 0, 0, self.width, self.height)
        self.x.XRaiseWindow(self.dpy, self.window)
        self.x.XSync(self.dpy, 0)

    def close(self):
        super().close()
        try:
            self.x.XDestroyWindow(self.dpy, self.window)
            self.x.XCloseDisplay(self.dpy)
        except Exception:
            pass


class MemoryOverlay(_Overlay):
    """Keeps notes without showing them (tests, and desktops with no layer)."""

    name = "memory"

    def __init__(self, width=1920, height=1080):
        super().__init__()
        self.width, self.height = width, height
        self.presented = []

    def present(self, notes):
        self.presented.append([note.id for note in notes])


def open_overlay(backend_name=None):
    """The best notes layer for this desktop. Raises OverlayUnavailable."""
    forced = os.environ.get("RADSIM_NOTES_BACKEND", "").strip().lower()
    wayland = bool(os.environ.get("WAYLAND_DISPLAY") or os.environ.get("RADSIM_COMPUTER_WAYLAND_DISPLAY"))
    errors = []
    order = [forced] if forced else (["wayland", "x11"] if wayland else ["x11"])
    if backend_name == "macos" and not forced:
        raise OverlayUnavailable("Notes on screen are Linux-only for now; on a Mac RadSim reports in text instead")
    for kind in order:
        try:
            if kind == "wayland":
                return WaylandOverlay()
            if kind == "x11" and os.environ.get("DISPLAY"):
                return X11Overlay()
            if kind == "memory":
                return MemoryOverlay()
        except Exception as error:  # try the next one, keep the reason
            errors.append(f"{kind}: {error}")
    raise OverlayUnavailable("Notes cannot be shown here. " + "; ".join(errors or ["no display found"]))
