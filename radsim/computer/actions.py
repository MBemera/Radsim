"""The computer tool's action language: parse, check and scale.

One tool call carries a list of actions. Sending several actions per
call (click the field, type, press Enter) is the biggest speed-up a
turn-based model can get: one model round trip instead of three.

Coordinates are in the space of the last screenshot the model saw. The
session scales them to real screen pixels.
"""

from dataclasses import dataclass, field

ACTION_TYPES = (
    "click",
    "double_click",
    "triple_click",
    "right_click",
    "middle_click",
    "move",
    "drag",
    "mouse_down",
    "mouse_up",
    "scroll",
    "type",
    "key",
    "wait",
    "screenshot",
    "cursor_position",
    "path",
    "open_app",
    "note",
    "clear_notes",
)

POINTER_ACTIONS = {
    "click", "double_click", "triple_click", "right_click", "middle_click",
    "move", "drag", "mouse_down", "mouse_up", "scroll",
}

MAX_ACTIONS_PER_CALL = 50
MAX_TYPE_CHARS = 4000
MAX_WAIT_MS = 10000
MAX_SCROLL_CLICKS = 50

# Friendly key names -> X keysym names. macOS uses the same names and
# maps them to virtual key codes in its backend.
KEY_ALIASES = {
    "enter": "Return", "return": "Return", "esc": "Escape", "escape": "Escape",
    "tab": "Tab", "space": "space", "backspace": "BackSpace", "delete": "Delete", "del": "Delete",
    "insert": "Insert", "home": "Home", "end": "End", "pageup": "Prior", "page_up": "Prior",
    "pagedown": "Next", "page_down": "Next", "up": "Up", "down": "Down", "left": "Left", "right": "Right",
    "ctrl": "Control_L", "control": "Control_L", "shift": "Shift_L", "alt": "Alt_L", "option": "Alt_L",
    "super": "Super_L", "win": "Super_L", "meta": "Super_L", "cmd": "Super_L", "command": "Super_L",
    "capslock": "Caps_Lock", "printscreen": "Print", "menu": "Menu",
    "plus": "plus", "minus": "minus", "comma": "comma", "period": "period", "slash": "slash",
}
for _n in range(1, 25):
    KEY_ALIASES[f"f{_n}"] = f"F{_n}"

MODIFIER_KEYS = {"Control_L", "Shift_L", "Alt_L", "Super_L"}

# Actions that may name a control ("target") instead of giving x and y.
TARGET_ACTIONS = {"click", "double_click", "triple_click", "right_click", "middle_click", "move", "note"}
MAX_TARGET_CHARS = 200
MAX_PATH_POINTS = 400
MAX_NOTE_ID = 40
MAX_NOTE_TEXT = 600
MAX_NOTE_SECONDS = 3600
NOTE_COLORS = ("yellow", "red", "green", "blue", "cyan", "orange", "pink", "purple", "white", "black")
NOTE_SIZES = ("small", "normal", "large")
# Actions that only draw on RadSim's own notes layer: nothing in any app
# is touched, so they never need a yes and never wait for the screen.
NOTE_ACTIONS = {"note", "clear_notes"}


class ActionError(ValueError):
    """An action the model sent cannot be run."""


@dataclass
class Action:
    type: str
    x: int | None = None
    y: int | None = None
    to_x: int | None = None
    to_y: int | None = None
    text: str = ""
    keys: list = field(default_factory=list)
    dx: int = 0
    dy: int = 0
    ms: int = 0
    button: int = 1
    target: str = ""  # a control's name, found through the accessibility tree
    role: str = ""
    nth: int | None = None
    screen: tuple | None = None  # set when a target is resolved (screen point)
    found: str = ""  # what the target matched
    find_ms: float = 0.0
    points: list = field(default_factory=list)  # path, or a note's stroke
    note_id: str = ""
    note_ids: list | None = None  # clear_notes: None means every note
    box: tuple | None = None  # a note's box, screenshot coordinates
    color: str = "yellow"
    size: str = "normal"
    seconds: float = 0.0  # a note's life; 0 means until cleared
    app: str = ""

    def describe(self):
        """Short human text for prompts and logs (typed text is not shown)."""
        if self.type == "type":
            return f"type {len(self.text)} characters"
        if self.type == "key":
            return "press " + "+".join(self.keys)
        if self.type in ("drag",):
            return f"drag ({self.x},{self.y}) to ({self.to_x},{self.to_y})"
        if self.type == "scroll":
            return f"scroll dx={self.dx} dy={self.dy} at ({self.x},{self.y})"
        if self.target:
            return f"{self.type} on {self.target!r}"
        if self.type in POINTER_ACTIONS:
            return f"{self.type} at ({self.x},{self.y})"
        if self.type == "wait":
            return f"wait {self.ms} ms"
        if self.type == "path":
            return f"draw a path of {len(self.points)} points"
        if self.type == "open_app":
            return f"open the app {self.app!r}"
        if self.type == "note":
            return f"note {self.note_id!r}"
        if self.type == "clear_notes":
            return "clear notes" if self.note_ids is None else f"clear notes {self.note_ids}"
        return self.type


def parse_key_combo(combo):
    """Turn 'ctrl+shift+t' or ['ctrl','shift','t'] into keysym names."""
    if isinstance(combo, str):
        parts = [part.strip() for part in combo.replace(" ", "").split("+")] if combo != "+" else ["plus"]
    else:
        parts = [str(part).strip() for part in combo]
    names = []
    for part in parts:
        if not part:
            raise ActionError(f"Bad key combo: {combo!r}")
        lowered = part.lower()
        if lowered in KEY_ALIASES:
            names.append(KEY_ALIASES[lowered])
        elif len(part) == 1:
            names.append(part)
        else:
            names.append(part)  # Raw keysym name such as 'KP_Enter' or 'XF86AudioMute'.
    return names


def _int(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ActionError(f"'{name}' must be a number")
    return int(round(value))


def parse_actions(raw_actions):
    """Validate a list of action dicts from the model."""
    if isinstance(raw_actions, dict):
        raw_actions = [raw_actions]
    if not isinstance(raw_actions, list) or not raw_actions:
        raise ActionError("'actions' must be a non-empty list")
    if len(raw_actions) > MAX_ACTIONS_PER_CALL:
        raise ActionError(f"At most {MAX_ACTIONS_PER_CALL} actions per call")
    actions = []
    for index, raw in enumerate(raw_actions):
        if not isinstance(raw, dict):
            raise ActionError(f"Action {index} must be an object")
        kind = raw.get("action") or raw.get("type")
        if kind not in ACTION_TYPES:
            raise ActionError(f"Action {index}: unknown action {kind!r}. Use one of: {', '.join(ACTION_TYPES)}")
        action = Action(type=kind)
        target = raw.get("target")
        if target is not None:
            if kind not in TARGET_ACTIONS:
                raise ActionError(f"Action {index} ({kind}) cannot use target; give x and y")
            if not isinstance(target, str) or not target.strip() or len(target) > MAX_TARGET_CHARS:
                raise ActionError(f"Action {index}: target must be a control's name, e.g. 'Save button'")
            if "x" in raw or "y" in raw:
                raise ActionError(f"Action {index}: give target or x and y, not both")
            action.target = target.strip()
            role = raw.get("role", "")
            action.role = role if isinstance(role, str) else ""
            if raw.get("nth") is not None:
                action.nth = _int(raw["nth"], "nth")
                if action.nth < 1:
                    raise ActionError(f"Action {index}: nth counts from 1 (the top match)")
        elif kind in POINTER_ACTIONS:
            if "x" in raw or "y" in raw or kind not in ("mouse_down", "mouse_up", "scroll"):
                if "x" not in raw or "y" not in raw:
                    raise ActionError(f"Action {index} ({kind}) needs x and y")
                action.x = _int(raw["x"], "x")
                action.y = _int(raw["y"], "y")
        if kind == "drag":
            if "to_x" not in raw or "to_y" not in raw:
                raise ActionError(f"Action {index} (drag) needs to_x and to_y")
            action.to_x = _int(raw["to_x"], "to_x")
            action.to_y = _int(raw["to_y"], "to_y")
        if kind in ("mouse_down", "mouse_up"):
            button = raw.get("button", "left")
            action.button = {"left": 1, "middle": 2, "right": 3}.get(button, None) if isinstance(button, str) else _int(button, "button")
            if action.button not in (1, 2, 3):
                raise ActionError(f"Action {index}: button must be left, middle or right")
        if kind == "scroll":
            action.dx = _int(raw.get("dx", 0), "dx")
            action.dy = _int(raw.get("dy", 0), "dy")
            if not action.dx and not action.dy:
                raise ActionError(f"Action {index} (scroll) needs dx or dy")
            if abs(action.dx) > MAX_SCROLL_CLICKS or abs(action.dy) > MAX_SCROLL_CLICKS:
                raise ActionError(f"Action {index}: scroll at most {MAX_SCROLL_CLICKS} clicks")
        if kind == "type":
            text = raw.get("text")
            if not isinstance(text, str) or not text:
                raise ActionError(f"Action {index} (type) needs text")
            if len(text) > MAX_TYPE_CHARS:
                raise ActionError(f"Action {index}: type at most {MAX_TYPE_CHARS} characters per action")
            action.text = text
        if kind == "key":
            keys = raw.get("keys", raw.get("key"))
            if not keys:
                raise ActionError(f"Action {index} (key) needs keys, e.g. 'ctrl+s'")
            action.keys = parse_key_combo(keys)
        if kind == "wait":
            action.ms = max(0, min(MAX_WAIT_MS, _int(raw.get("ms", 500), "ms")))
        if kind == "path":
            action.points = _points(raw.get("points"), index, minimum=2)
            action.ms = max(0, min(MAX_WAIT_MS, _int(raw.get("ms", 0), "ms")))
        if kind == "open_app":
            app = raw.get("app") or raw.get("name")
            if not isinstance(app, str) or not app.strip() or len(app) > 100 or any(c in app for c in "/\\;&|`$<>\n"):
                raise ActionError(f"Action {index} (open_app) needs the app's name, e.g. 'Firefox' (a name, not a path or command)")
            action.app = app.strip()
        if kind == "note":
            _parse_note(raw, action, index)
        if kind == "clear_notes":
            ids = raw.get("ids", raw.get("id"))
            if ids is None or ids == "all":
                action.note_ids = None
            else:
                ids = [ids] if isinstance(ids, str) else ids
                if not isinstance(ids, list) or not all(isinstance(i, str) and i for i in ids):
                    raise ActionError(f"Action {index} (clear_notes): ids must be a note id or a list of them")
                action.note_ids = ids
        actions.append(action)
    return actions


def _points(raw, index, minimum=1):
    if not isinstance(raw, list) or len(raw) < minimum:
        raise ActionError(f"Action {index}: points must be a list of at least {minimum} [x, y] pairs")
    if len(raw) > MAX_PATH_POINTS:
        raise ActionError(f"Action {index}: at most {MAX_PATH_POINTS} points")
    points = []
    for point in raw:
        if not isinstance(point, (list, tuple)) or len(point) != 2:
            raise ActionError(f"Action {index}: each point is [x, y]")
        points.append((_int(point[0], "x"), _int(point[1], "y")))
    return points


def _parse_note(raw, action, index):
    note_id = raw.get("id")
    if not isinstance(note_id, str) or not note_id.strip() or len(note_id) > MAX_NOTE_ID:
        raise ActionError(f"Action {index} (note) needs an id (a short name, e.g. 'score'); the same id updates the note")
    action.note_id = note_id.strip()
    text = raw.get("text", "")
    if not isinstance(text, str) or len(text) > MAX_NOTE_TEXT:
        raise ActionError(f"Action {index} (note): text is at most {MAX_NOTE_TEXT} characters")
    action.text = text
    if raw.get("points") is not None:
        action.points = _points(raw["points"], index, minimum=2)
    box = raw.get("box")
    if box is not None:
        if not isinstance(box, list) or len(box) != 4:
            raise ActionError(f"Action {index} (note): box is [x1, y1, x2, y2]")
        action.box = tuple(_int(value, "box") for value in box)
    if not text and not action.points and action.box is None:
        raise ActionError(f"Action {index} (note) needs text, points or box")
    if text and not action.target and ("x" not in raw or "y" not in raw):
        raise ActionError(f"Action {index} (note) with text needs x and y (its top-left corner) or a target to sit beside")
    if "x" in raw and "y" in raw:
        action.x, action.y = _int(raw["x"], "x"), _int(raw["y"], "y")
    color = raw.get("color", "yellow")
    if color not in NOTE_COLORS:
        raise ActionError(f"Action {index} (note): color is one of {', '.join(NOTE_COLORS)}")
    action.color = color
    size = raw.get("size", "normal")
    if size not in NOTE_SIZES:
        raise ActionError(f"Action {index} (note): size is small, normal or large")
    action.size = size
    seconds = raw.get("seconds", 0)
    action.seconds = max(0.0, min(MAX_NOTE_SECONDS, float(_int(seconds, "seconds")))) if seconds else 0.0


@dataclass
class Scaler:
    """Maps model (screenshot) coordinates to screen coordinates."""

    screen_width: int
    screen_height: int
    image_width: int
    image_height: int

    def to_screen(self, x, y):
        sx = x * self.screen_width / self.image_width
        sy = y * self.screen_height / self.image_height
        # Clamp so an off-by-one at the edge never misses the screen.
        return (
            max(0, min(self.screen_width - 1, int(round(sx)))),
            max(0, min(self.screen_height - 1, int(round(sy)))),
        )

    def to_image(self, x, y):
        return (
            int(round(x * self.image_width / self.screen_width)),
            int(round(y * self.image_height / self.screen_height)),
        )

    def in_bounds(self, x, y):
        return 0 <= x < self.image_width and 0 <= y < self.image_height
