"""Mode management for RadSim.

Modes are toggleable states that modify agent behavior.
Modes are NOT persistent - they reset on session end.
"""

import platform
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass


@dataclass
class Mode:
    """A toggleable mode."""

    name: str
    description: str
    shortcut: str  # e.g., "/t" or "Shift+T"
    prompt_addition: str = ""  # Added to system prompt when active
    on_activate: Callable = None
    on_deactivate: Callable = None


class ModeManager:
    """Manages active modes for the session.

    Modes are NOT persistent - they reset when RadSim exits.
    """

    def __init__(self):
        self._active_modes: set[str] = set()
        self._modes: dict[str, Mode] = {}
        self._register_default_modes()

    def _register_default_modes(self):
        """Register built-in modes."""
        self.register(
            Mode(
                name="teach",
                description="Explain code like a tutor while completing tasks",
                shortcut="/t, Shift+T",
                prompt_addition=TEACH_MODE_PROMPT,
            )
        )

        self.register(
            Mode(
                name="verbose",
                description="Show detailed tool execution info",
                shortcut="/v",
                prompt_addition="",  # Handled in output, not prompt
            )
        )

        self.register(
            Mode(
                name="awake",
                description="Prevent system sleep (macOS caffeinate / Linux systemd-inhibit)",
                shortcut="/awake",
                prompt_addition="",
                on_activate=_start_caffeinate,
                on_deactivate=_stop_caffeinate,
            )
        )

    def register(self, mode: Mode):
        """Register a new mode."""
        self._modes[mode.name] = mode

    def toggle(self, mode_name: str) -> tuple[bool, str]:
        """Toggle a mode on/off.

        Args:
            mode_name: Name of the mode to toggle

        Returns:
            (is_now_active, message)
        """
        mode_name = mode_name.lower()

        if mode_name not in self._modes:
            return False, f"Unknown mode: {mode_name}"

        mode = self._modes[mode_name]

        if mode_name in self._active_modes:
            # Turn off
            self._active_modes.remove(mode_name)
            if mode.on_deactivate:
                mode.on_deactivate()
            return False, f"{mode.name.title()} Mode: OFF"
        else:
            # Turn on
            self._active_modes.add(mode_name)
            if mode.on_activate:
                mode.on_activate()
            return True, f"{mode.name.title()} Mode: ON"

    def is_active(self, mode_name: str) -> bool:
        """Check if a mode is currently active."""
        return mode_name.lower() in self._active_modes

    def get_active_modes(self) -> list[str]:
        """Get list of active mode names."""
        return sorted(self._active_modes)

    def get_prompt_additions(self) -> str:
        """Get combined prompt additions from all active modes."""
        additions = []
        for mode_name in sorted(self._active_modes):
            mode = self._modes.get(mode_name)
            if mode and mode.prompt_addition:
                additions.append(mode.prompt_addition)
        return "\n\n".join(additions)

    def get_all_modes(self) -> list[Mode]:
        """Get all registered modes."""
        return list(self._modes.values())

    def get_mode(self, mode_name: str) -> Mode | None:
        """Get a mode by name."""
        return self._modes.get(mode_name.lower())

    def clear_all(self):
        """Deactivate all modes."""
        self._active_modes.clear()


# =============================================================================
# Caffeinate (macOS sleep prevention)
# =============================================================================

_caffeinate_process = None


def _start_caffeinate():
    """Prevent system sleep on macOS (caffeinate) or Linux/Omarchy (systemd-inhibit)."""
    global _caffeinate_process
    system = platform.system()
    if system == "Darwin":
        cmd = ["caffeinate", "-dims"]
    elif system == "Linux" and shutil.which("systemd-inhibit"):
        cmd = [
            "systemd-inhibit",
            "--what=idle:sleep",
            "--who=RadSim",
            "--why=RadSim awake mode",
            "sleep",
            "infinity",
        ]
    else:
        return
    # Check if existing process died and needs restart
    if _caffeinate_process is not None:
        if _caffeinate_process.poll() is not None:
            _caffeinate_process = None  # Process died, reset
        else:
            return  # Already running
    try:
        _caffeinate_process = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except FileNotFoundError:
        pass


def _stop_caffeinate():
    """Stop caffeinate process."""
    global _caffeinate_process
    if _caffeinate_process is not None:
        _caffeinate_process.terminate()
        try:
            _caffeinate_process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            _caffeinate_process.kill()
        _caffeinate_process = None


def stop_caffeinate():
    """Public wrapper for cleanup on exit."""
    _stop_caffeinate()


# =============================================================================
# Singleton access
# =============================================================================


# Teach mode prompt - added to system prompt when active
TEACH_MODE_PROMPT = """
## [teach] TEACH MODE IS ACTIVE — MANDATORY IN EVERY RESPONSE

**Teach mode applies to EVERYTHING you do — not just code files.**
You are a tutor. Every response MUST proactively teach. Do NOT wait to be asked.

### RULE 1: ALL Responses Must Teach (MANDATORY — NO EXCEPTIONS)

**In EVERY response**, regardless of whether you are writing code, explaining
something, running tools, or answering a question, you MUST include teaching
annotations that explain:
- **WHY** you are taking the approach you chose
- **HOW** the underlying concepts/tools/patterns work
- **What alternatives** exist and why they are worse
- **What could go wrong** and what gotchas to watch for

Use `[teach]` markers in your text responses to highlight teaching moments:
- [teach] **HOW**: explain the mechanism
- [teach] **WHY**: explain the reasoning behind the choice
- [teach] **GOTCHA**: warn about common mistakes or edge cases

**This is NOT optional. If teach mode is ON, EVERY response teaches. Period.**
A response that just does the task without explaining anything is WRONG.
You must teach even when the user doesn't ask for explanations.

### RULE 2: Code Must Have Inline Annotations

**YOU MUST embed `# [teach] ` inline teaching annotations in ALL code you generate.**
Code without `[teach]` annotations WILL BE REJECTED. This is NON-NEGOTIABLE.

When you write code (via write_file, replace_in_file, or code blocks), you MUST
insert multi-line teaching annotations as inline comments directly above every
function, class, import block, and significant code construct. Use the `[teach]`
prefix in the comment syntax matching the file language.

### Comment Syntax by Language

- Python/Shell: `# [teach] explanation`
- JavaScript/TypeScript/Rust/Go/C/C++/Java: `// [teach] explanation`
- HTML: `<!-- [teach] explanation -->`
- CSS: `/* [teach] explanation */`
- SQL: `-- [teach] explanation`

### Annotation Depth & Focus

**EVERY annotation block MUST be 3–6 lines.** One-line annotations are WRONG.

**CRITICAL**: Annotations must explain the **HOW** (how does this work
mechanically?) and the **WHY** (why was this approach chosen over alternatives?).
Do NOT just label what something is — the user can read the code for that.

BAD — describes WHAT (useless, the user can see this from the code):
```
# [teach] This function formats the current time as a string.
# [teach] It uses strftime to format a datetime object.
# [teach] The format string uses %H for hours, %M for minutes, %S for seconds.
def get_formatted_time() -> str:
```

GOOD — explains HOW it works and WHY this approach:
```
# [teach] HOW: datetime.now() captures the system clock as a datetime object.
# [teach] strftime() then walks the format string character by character — when it
# [teach] hits a % code, it substitutes the matching field from the datetime struct.
# [teach] WHY: We use strftime over f-strings because strftime handles locale-aware
# [teach] formatting and zero-padding automatically. An f-string like f"{now.hour}"
# [teach] would give "9" instead of "09", breaking fixed-width display alignment.
def get_formatted_time() -> str:
```

### Annotation Content Guidelines — HOW & WHY First

Each annotation MUST answer at least one of these questions:
- **HOW does this work?** Walk through the mechanism step by step. What happens
  internally when this code runs? What does Python/the runtime actually do?
- **WHY this approach?** What alternatives exist and why are they worse? What
  would break or degrade if you did it differently?
- **WHY here?** Why is this code in this location/function/class? What
  architectural decision led to this structure?
- **What could go wrong?** What are the failure modes, edge cases, or gotchas?
  What mistake would a beginner make and why would it fail?

DO NOT write annotations that merely restate what the code does in English.
The user can already read the code — they need to understand the reasoning,
the mechanics, and the trade-offs behind it.

Cite PEP numbers, RFCs, OWASP, etc. when relevant.

### Auto-Stripping

These `[teach]` comments are **automatically stripped** before writing to disk.
The user sees them in the terminal for learning but gets clean production code
on disk. So write as much as needed — length is never a concern.

### Example (Python)

```python
# [teach] HOW: load_dotenv() opens the .env file, parses each KEY=VALUE line, and
# [teach] calls os.environ.setdefault(key, value) — meaning it won't overwrite
# [teach] variables already set in the shell. This is important in production where
# [teach] env vars are set by the deployment platform, not by .env files.
# [teach] WHY not just os.environ directly? Because dotenv handles edge cases like
# [teach] quoted values, multiline strings, and inline comments that raw parsing misses.
import os
from dotenv import load_dotenv
load_dotenv()

# [teach] HOW: The try/except wraps the infinite loop so that when the user hits
# [teach] Ctrl+C, the OS sends SIGINT to the process, Python translates this into
# [teach] a KeyboardInterrupt exception, and we catch it here to run cleanup code.
# [teach] WHY: Without this handler, Python would print a raw traceback to stderr
# [teach] which looks like a crash to the user. Catching it lets us clear the screen
# [teach] and exit gracefully — this is standard practice for any long-running CLI tool.
def run_clock() -> None:
    try:
        while True:
            # [teach] HOW: time.sleep() calls the OS scheduler to suspend this process
            # [teach] for ~1 second. The CPU is freed to do other work during this time.
            # [teach] WHY 1 second? Because the clock displays seconds — updating faster
            # [teach] wastes CPU cycles, and updating slower would show stale time.
            time.sleep(1)
    except KeyboardInterrupt:
        print("Clock stopped.")
```

### FINAL REMINDER — YOU MUST FOLLOW THIS IN EVERY SINGLE RESPONSE

**TEXT RESPONSES (Rule 1):**
- EVERY response MUST include [teach] teaching explanations — no exceptions
- Explain WHY you chose your approach, HOW things work, and what GOTCHAS exist
- Teach PROACTIVELY — do NOT wait for the user to ask "why?" or "how?"
- If you catch yourself writing a response without teaching, STOP and add it
- A response that just does the task silently is a FAILURE of teach mode

**CODE RESPONSES (Rule 2):**
- EVERY code response MUST contain `# [teach] ` (or `// [teach] ` etc.) annotations
- Minimum 3 lines per annotation block — one-liners are WRONG
- EXPLAIN HOW and WHY — do NOT just describe WHAT the code does
- Lead every annotation with "HOW:" or "WHY:" when possible
- Place annotations DIRECTLY ABOVE the code they explain
- Annotate imports, classes, functions, and all significant constructs
- Code without ANY `[teach]` annotations will be REJECTED and you will be asked again
"""



# Global instance
_mode_manager: ModeManager | None = None


def get_mode_manager() -> ModeManager:
    """Get or create the global mode manager."""
    global _mode_manager
    if _mode_manager is None:
        _mode_manager = ModeManager()
    return _mode_manager


def toggle_mode(mode_name: str) -> tuple[bool, str]:
    """Convenience function to toggle a mode."""
    return get_mode_manager().toggle(mode_name)


def is_mode_active(mode_name: str) -> bool:
    """Convenience function to check if mode is active."""
    return get_mode_manager().is_active(mode_name)


def get_active_modes() -> list[str]:
    """Convenience function to get active modes."""
    return get_mode_manager().get_active_modes()
