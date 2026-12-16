"""Safety for computer use: stop switch, risky-act gate, limits, audit.

Skydive's lessons, cut down to what a local agent can do:

* The person can always take back control. Moving the mouse, holding
  Escape, or creating ~/.radsim/computer.stop ends the current run
  before the next action.
* Acts with outside effects (sending, deleting, paying, running
  destructive shell commands) pause for a yes. The model must say so
  with confirm_reason, and a local check also looks at what is typed
  and which window is in front, so a model that forgets still gets
  stopped.
* Some acts are never sent: payment card numbers, private keys, and
  key chords that kill the session or switch consoles.
* Every run is logged without the typed text.
"""

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

ALLOW, CONFIRM, BLOCK = "allow", "confirm", "block"

POINTER_TOLERANCE_PX = 3
DEFAULT_MAX_ACTIONS_PER_SESSION = 5000

STOP_FILE = Path.home() / ".radsim" / "computer.stop"
AUDIT_FILE = Path.home() / ".radsim" / "computer_audit.jsonl"

# Window titles where an Enter or a click after typing often sends,
# posts, pays or submits. Matching is case-insensitive.
SEND_CONTEXTS = re.compile(
    r"\b(mail|gmail|outlook|inbox|compose|slack|teams|discord|whatsapp|messages|messenger|telegram|signal|"
    r"chat|linkedin|twitter|x\.com|threads|facebook|instagram|reddit|bank|banking|pay|payment|paypal|"
    r"checkout|cart|order|stripe|invoice|transfer)\b",
    re.IGNORECASE,
)
TERMINAL_CONTEXTS = re.compile(r"\b(terminal|konsole|alacritty|kitty|ghostty|wezterm|xterm|iterm|bash|zsh|fish|ssh)\b", re.IGNORECASE)
# Click targets (by name) that send, pay, delete or submit.
RISKY_TARGETS = re.compile(
    r"\b(send|post|publish|tweet|reply all|submit|pay|buy|purchase|checkout|place order|order now|transfer|"
    r"delete|remove|erase|discard|uninstall|format|wipe|confirm|sign)\b",
    re.IGNORECASE,
)
# Windows the agent must not drive at all.
NO_CONTROL_CONTEXTS = re.compile(r"\b(1password|bitwarden|keepass|keychain access|lastpass|dashlane)\b", re.IGNORECASE)

BLOCKED_CHORDS = [
    {"Control_L", "Alt_L", "Delete"},
    {"Control_L", "Alt_L", "BackSpace"},
] + [{"Control_L", "Alt_L", f"F{n}"} for n in range(1, 13)]

SECRET_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\b(sk|rk|pk)-[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"),
    re.compile(r"\bxox[abpr]-[A-Za-z0-9-]{10,}\b"),
]
CARD_CANDIDATE = re.compile(r"(?:\d[ -]?){13,19}")


def _luhn_ok(digits):
    total = 0
    for index, char in enumerate(reversed(digits)):
        value = int(char)
        if index % 2 == 1:
            value *= 2
            if value > 9:
                value -= 9
        total += value
    return total % 10 == 0


def contains_card_number(text):
    for match in CARD_CANDIDATE.finditer(text):
        digits = re.sub(r"\D", "", match.group())
        if 13 <= len(digits) <= 19 and _luhn_ok(digits) and len(set(digits)) > 1:
            return True
    return False


def contains_secret(text):
    return any(pattern.search(text) for pattern in SECRET_PATTERNS)


def _destructive_line(text):
    """True when a typed line is a destructive shell command."""
    try:
        from ..tools import DESTRUCTIVE_COMMANDS
        from ..tools.command_analysis import is_destructive_command
    except Exception:  # pragma: no cover - analysis is part of RadSim
        return bool(re.search(r"\b(rm|mkfs|dd|shutdown|reboot|chmod|chown)\b", text))
    for line in text.splitlines() or [text]:
        line = line.strip()
        if line and is_destructive_command(line, DESTRUCTIVE_COMMANDS):
            return True
    return False


@dataclass
class Review:
    decision: str
    reasons: list = field(default_factory=list)

    @property
    def allowed(self):
        return self.decision == ALLOW


def review_actions(actions, window_title="", confirm_reason=""):
    """Decide allow / confirm / block for one batch of actions."""
    block, confirm = [], []
    title = window_title or ""
    if NO_CONTROL_CONTEXTS.search(title):
        block.append(f"The front window ('{title[:60]}') is a password manager; RadSim does not control it")

    typed = False
    for index, action in enumerate(actions):
        if action.type == "type":
            if contains_card_number(action.text):
                block.append("Typing a payment card number is not allowed")
            if contains_secret(action.text):
                confirm.append("The text looks like a secret key or token")
            if "\n" in action.text and _destructive_line(action.text):
                confirm.append("The typed text runs a destructive shell command")
            typed = True
        elif action.type == "key":
            keys = set(action.keys)
            if any(chord <= keys for chord in BLOCKED_CHORDS):
                block.append(f"Key chord {'+'.join(action.keys)} can end the session; it is not allowed")
            submit = "Return" in keys or "KP_Enter" in keys
            if submit and typed:
                previous = "".join(a.text for a in actions[:index] if a.type == "type")
                if TERMINAL_CONTEXTS.search(title) and _destructive_line(previous):
                    confirm.append("Enter would run a destructive shell command")
                elif SEND_CONTEXTS.search(title):
                    confirm.append(f"Enter after typing in '{title[:60]}' may send or submit")
        elif action.type in ("click", "double_click") and typed and SEND_CONTEXTS.search(title):
            confirm.append(f"Clicking after typing in '{title[:60]}' may send or submit")
        if getattr(action, "target", None) and action.type != "move" and RISKY_TARGETS.search(action.target):
            confirm.append(f"Clicking '{action.target[:60]}' may send, pay, delete or submit")

    if confirm_reason:
        confirm.insert(0, confirm_reason.strip()[:200])
    if block:
        return Review(BLOCK, block)
    if confirm:
        # Keep the order but drop repeats.
        return Review(CONFIRM, list(dict.fromkeys(confirm)))
    return Review(ALLOW, [])


class StopRequested(RuntimeError):
    """The person took back control."""


class KillSwitch:
    """Watches for the person taking back control between actions."""

    def __init__(self, backend, stop_file=STOP_FILE, tolerance=POINTER_TOLERANCE_PX):
        self.backend = backend
        self.stop_file = Path(stop_file)
        self.tolerance = tolerance
        self.expected_pointer = None
        self.forced = None  # a stop asked for in words or by the hotkey

    def request_stop(self, reason="Stopped: the user said stop"):
        """Stop the next action (voice "stop", the hotkey, turning RadSim off)."""
        self.forced = reason

    def clear_stop(self):
        self.forced = None

    def arm(self):
        """Call before a run; forgets old pointer state."""
        self.expected_pointer = None
        if self.stop_file.exists():
            raise StopRequested(f"Stop file {self.stop_file} exists. Delete it to allow computer use again.")

    def note_pointer(self, x, y):
        self.expected_pointer = (x, y)

    def check(self):
        if self.forced:
            raise StopRequested(self.forced)
        if self.stop_file.exists():
            raise StopRequested("Stopped: the stop file was created")
        keys_down = getattr(self.backend, "keys_down", None)
        if keys_down is not None and keys_down(["Escape"]):
            raise StopRequested("Stopped: Escape is held down")
        if self.expected_pointer is not None and getattr(self.backend, "live_pointer", True):
            try:
                px, py = self.backend.pointer()
            except (RuntimeError, OSError):
                return  # This backend cannot read the pointer.
            ex, ey = self.expected_pointer
            if abs(px - ex) > self.tolerance or abs(py - ey) > self.tolerance:
                raise StopRequested("Stopped: the mouse was moved by hand")


class ActionBudget:
    """Caps how many actions one session may send."""

    def __init__(self, limit=DEFAULT_MAX_ACTIONS_PER_SESSION):
        self.limit = limit
        self.used = 0

    def take(self, count):
        if self.used + count > self.limit:
            raise StopRequested(f"Action limit for this session reached ({self.limit}). Start a new session.")
        self.used += count


def audit(record, path=AUDIT_FILE):
    """Append one run to the audit log. Never stores typed text."""
    try:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        record = dict(record, ts=time.time())
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\n")
    except OSError:
        pass
