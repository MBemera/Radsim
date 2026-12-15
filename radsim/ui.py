"""Terminal UI mapping for RadSim using rich."""

import logging
import sys
import time

from .mascot_spinner import MASCOT_STATIC
from .terminal import supports_color
from .theme import (
    glyph,
    load_active_animation_level,
    load_active_palette,
    tool_category,
)

logger = logging.getLogger(__name__)

_PTK_AVAILABLE = None
_prompt_session = None
_console_instance = None
_mascot_registered = False

# RadSim palette — sourced from ~/.radsim/settings.json (user-selectable).
# Falls back to DEFAULT_PALETTE ("soft-neon") on first run.
COLORS = dict(load_active_palette()["colors"])


def _build_theme(colors):
    from rich.theme import Theme

    return Theme(
        {
            "primary": colors["primary"],
            "success": colors["success"],
            "warning": colors["warning"],
            "error": colors["error"],
            "muted": colors["muted"],
            "accent": colors["accent"],
            "subtle": colors["subtle"],
            "info": colors["primary"],
            "prompt": colors["primary"],
        }
    )


def _ensure_mascot_spinner():
    global _mascot_registered
    if not _mascot_registered:
        from .mascot_spinner import register_mascot_spinner

        register_mascot_spinner()
        _mascot_registered = True


def _get_console():
    """Lazily instantiate the Rich Console on first UI output."""
    global _console_instance
    if _console_instance is None:
        from rich.console import Console

        _console_instance = Console(
            theme=_build_theme(COLORS),
            force_terminal=True if supports_color() else False,
        )
    return _console_instance


class _LazyConsoleProxy:
    """Proxy to the lazily instantiated Rich Console for zero-cost import."""

    def __getattr__(self, name):
        return getattr(_get_console(), name)

    def __setattr__(self, name, value):
        setattr(_get_console(), name, value)

    def __delattr__(self, name):
        delattr(_get_console(), name)


console = _LazyConsoleProxy()

TOOL_TAG_WIDTH = 10
TOOL_ARGUMENT_WIDTH = 34
TOOL_RESULT_WIDTH = 14
TOOL_FAIL_WIDTH = 12


def reload_theme():
    """Rebuild COLORS and push a new theme onto the console after a /theme change."""
    global COLORS
    COLORS = dict(load_active_palette()["colors"])
    if _console_instance is not None:
        _console_instance.push_theme(_build_theme(COLORS))


def _pad_text(value, width):
    if len(value) <= width:
        return value.ljust(width)
    ellipsis = glyph("ellipsis")
    trim_width = max(width - len(ellipsis), 0)
    return f"{value[:trim_width]}{ellipsis}"


def _clear_inline_line():
    from rich.control import Control
    from rich.segment import ControlType

    console.control(Control.move_to_column(0), Control((ControlType.ERASE_IN_LINE, 2)))
    console.file.flush()


def _rewrite_inline(renderable):
    _clear_inline_line()
    console.print(renderable, end="")
    console.file.flush()


def _tool_line(verb, color_name, argument, result, duration="", status=None):
    from rich.text import Text

    text = Text()

    tag = f"[{verb}]"
    tag_padding = " " * max(TOOL_TAG_WIDTH - len(tag), 1)
    text.append("  [", style="muted")
    text.append(verb, style=color_name)
    text.append("]", style="muted")
    text.append(tag_padding, style="muted")

    text.append(_pad_text(argument, TOOL_ARGUMENT_WIDTH), style="muted")

    if status:
        text.append(_pad_text(status, TOOL_FAIL_WIDTH), style="error")
        if result:
            text.append(result)
            if duration:
                text.append("   ")
        if duration:
            text.append(duration, style="muted")
        return text

    text.append(_pad_text(result, TOOL_RESULT_WIDTH))
    if duration:
        text.append(duration, style="muted")
    return text


class _KineticWaveRenderable:
    """Rich renderable drawing a TrueColor primary->accent harmonic wave spinner."""

    def __init__(self, message: str):
        self.message = message
        self._start = time.monotonic()

    def __rich__(self):
        from rich.text import Text

        from .banner import _active_rgb_palette, _lerp_rgb
        from .mascot_spinner import MASCOT_FRAMES, MASCOT_INTERVAL_MS

        elapsed_ms = (time.monotonic() - self._start) * 1000.0
        frame_idx = int(elapsed_ms // MASCOT_INTERVAL_MS) % len(MASCOT_FRAMES)
        frame = MASCOT_FRAMES[frame_idx]

        colors = _active_rgb_palette()
        primary = colors["primary"]
        accent = colors["accent"]
        white = colors["white"]

        text = Text("  ")
        denom = max(len(frame) - 1, 1)
        for col, ch in enumerate(frame):
            rgb = _lerp_rgb(primary, accent, col / denom)
            if ch in ("▇", "█"):
                rgb = _lerp_rgb(rgb, white, 0.35)
            text.append(ch, style=f"rgb({rgb[0]},{rgb[1]},{rgb[2]})")
        text.append("  ")
        text.append(self.message, style="primary")
        return text


class Spinner:
    """Contextual TrueColor kinetic wave spinner for Ghostty and modern terminals."""

    def __init__(self, message="Thinking...", delay=0.1, style="dots"):
        self.message = message
        self.delay = delay
        self.style = style
        self.animation_level = load_active_animation_level()
        self.status = None
        self._renderable = None
        self.is_active = False
        self._inline_visible = False

    def start(self):
        """Start the spinner."""
        if self.is_active:
            return

        if self.animation_level == "full":
            from rich.live import Live

            self._renderable = _KineticWaveRenderable(self.message)
            self.status = Live(
                self._renderable,
                console=_get_console(),
                refresh_per_second=16,
                transient=True,
            )
            self.status.start()
        elif self.animation_level == "subtle":
            console.print(f"  {MASCOT_STATIC} {self.message}", style="primary", end="")
            console.file.flush()
            self._inline_visible = True

        self.is_active = True

    def update(self, message):
        """Update the spinner message."""
        self.message = message
        if self.animation_level == "full" and self._renderable is not None:
            self._renderable.message = message
        elif self.animation_level == "subtle" and self._inline_visible:
            from rich.text import Text

            _rewrite_inline(Text(f"  {MASCOT_STATIC} {self.message}", style="primary"))

    def stop(self):
        """Stop the spinner."""
        if not self.is_active:
            return

        if self.animation_level == "full" and self.status is not None:
            self.status.stop()
        elif self.animation_level == "subtle" and self._inline_visible:
            _clear_inline_line()
            self._inline_visible = False

        self.status = None
        self._renderable = None
        self.is_active = False

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.stop()


class ToolEventHandle:
    """A single-line tool event that can be updated in place."""

    def __init__(self, tool_name, argument):
        self.tool_name = tool_name
        self.argument = argument
        self.verb, self.color_name = tool_category(tool_name)
        self.animation_level = load_active_animation_level()
        self.can_rewrite = self.animation_level != "off" and sys.stdout.isatty()
        self.is_finished = False

        if self.can_rewrite:
            _rewrite_inline(
                _tool_line(
                    self.verb,
                    self.color_name,
                    self.argument,
                    f"running{glyph('ellipsis')}",
                )
            )

    def update(self, argument):
        """Rewrite the argument column while the tool is still running."""
        if self.is_finished:
            return

        self.argument = argument
        if self.can_rewrite:
            _rewrite_inline(
                _tool_line(
                    self.verb,
                    self.color_name,
                    self.argument,
                    f"running{glyph('ellipsis')}",
                )
            )

    def finish(self, ok, result, duration_ms, error=None):
        """Render the final tool state."""
        if self.is_finished:
            return

        duration = ""
        if duration_ms is not None:
            if duration_ms < 1000:
                duration = f"{duration_ms:.0f}ms"
            else:
                duration = f"{duration_ms / 1000:.1f}s"

        line = _tool_line(
            self.verb,
            self.color_name,
            self.argument,
            result,
            duration=duration,
            status=None if ok else "fail",
        )

        if self.can_rewrite:
            _clear_inline_line()
            console.print(line)
        else:
            console.print(line)

        if not ok and error:
            # markup=False: error text comes from tools and files, so
            # bracketed content must never be interpreted as rich markup.
            error_lines = error.splitlines()
            console.print(f"  └ error: {error_lines[0]}", style="error", markup=False)
            for extra_line in error_lines[1:]:
                console.print(f"           {extra_line}", style="error", markup=False)

        self.is_finished = True

    def __del__(self):
        if __debug__ and not self.is_finished:
            logger.warning("ToolEventHandle for %s was not finished before cleanup", self.tool_name)


def tool_event(tool_name, argument):
    """Create a single-line tool event handle."""
    return ToolEventHandle(tool_name, argument)


class PhaseProgressBar:
    """Progress bar for operations with known multiple steps."""

    def __init__(self, total_steps, description="Processing..."):
        from rich.progress import (
            BarColumn,
            Progress,
            SpinnerColumn,
            TaskProgressColumn,
            TextColumn,
            TimeElapsedColumn,
        )

        _ensure_mascot_spinner()
        self.progress = Progress(
            SpinnerColumn(spinner_name="mascot", style="primary"),
            TextColumn("[primary]{task.description}"),
            BarColumn(complete_style="primary", finished_style="success"),
            TaskProgressColumn(),
            TextColumn("[muted]({task.completed}/{task.total})[/muted]"),
            TimeElapsedColumn(),
            console=_get_console(),
            transient=True,
        )
        self.task_id = self.progress.add_task(description, total=total_steps)
        self.is_active = False

    def start(self):
        if not self.is_active:
            self.progress.start()
            self.is_active = True

    def update(self, advance=1, description=None):
        kwargs = {"advance": advance}
        if description:
            kwargs["description"] = description
        self.progress.update(self.task_id, **kwargs)

    def stop(self):
        if self.is_active:
            self.progress.stop()
            self.is_active = False

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.stop()


def print_prompt(active_modes: list = None, registry=None) -> str:
    """Print the distinctive RadSim prompt and capture input.

    When a CommandRegistry is supplied and prompt_toolkit is available on
    a TTY, an inline dropdown of registered slash commands appears as soon
    as the user types `/`, filtering alphabetically as more characters are
    typed (Codex / Claude Code CLI style).

    Returns:
        The user's string input.
    """
    mode_prefix = ""
    if active_modes:
        mode_tags = " ".join(f"[{mode}]" for mode in active_modes)
        mode_prefix = f"[accent]{mode_tags}[/accent] "

    prompt = mode_prefix + f"[primary]{glyph('prompt')}[/primary] "

    if registry is not None and sys.stdin.isatty():
        prompt_toolkit = _load_prompt_toolkit()
        if prompt_toolkit is not None:
            return _prompt_with_completions(prompt, registry, prompt_toolkit)

    return console.input(prompt)


def _load_prompt_toolkit():
    """Load interactive prompt dependencies only when completions are needed."""
    global _PTK_AVAILABLE
    try:
        from prompt_toolkit import PromptSession
        from prompt_toolkit.formatted_text import ANSI
        from prompt_toolkit.patch_stdout import patch_stdout
    except ImportError:
        _PTK_AVAILABLE = False
        return None

    _PTK_AVAILABLE = True
    return PromptSession, ANSI, patch_stdout


def _build_prompt_key_bindings():
    """Bind Ctrl+B at the prompt to toggle the right-side Task Bar live."""
    try:
        from prompt_toolkit.key_binding import KeyBindings
    except ImportError:
        return None

    kb = KeyBindings()

    @kb.add("c-b")
    def _toggle_task_sidebar(event):
        from .task_sidebar import get_task_sidebar

        get_task_sidebar().toggle()

    return kb


def _prompt_with_completions(prompt, registry, prompt_toolkit):
    """Read interactive input with slash-command completions."""
    PromptSession, ANSI, patch_stdout = prompt_toolkit
    from .command_completer import build_completer

    global _prompt_session
    if _prompt_session is None:
        kb = _build_prompt_key_bindings()
        try:
            _prompt_session = PromptSession(key_bindings=kb) if kb is not None else PromptSession()
        except TypeError:
            _prompt_session = PromptSession()

    with console.capture() as cap:
        console.print(prompt, end="")
    ansi_prompt = ANSI(cap.get().rstrip("\n"))

    with patch_stdout(raw=True):
        return _prompt_session.prompt(
            ansi_prompt,
            completer=build_completer(registry),
            complete_while_typing=True,
        )


def print_success(message):
    console.print(f"  [success]ok[/success] {message}")


def print_error(message):
    console.print(f"  [error]error:[/error] {message}")


def print_warning(message):
    console.print(f"  [warning]warning:[/warning] {message}")


def print_info(message):
    console.print(f"  [muted]{message}[/muted]")


class LiveStatusTable:
    """Real-time updating status table for parallel or multiple operations."""

    def __init__(self, title="Operations"):
        from rich.live import Live
        from rich.table import Table

        self.table = Table(title=title, style="primary", border_style="primary")
        self.table.add_column("Task", style="cyan")
        self.table.add_column("Status", justify="center")
        self.table.add_column("Duration", justify="right", style="muted")

        self.tasks = {}
        self.live = Live(self.table, console=_get_console(), refresh_per_second=4)

    def add_task(self, name, status="[warning]pending[/warning]", duration="--"):
        """Add a new task to the table."""
        self.tasks[name] = {"status": status, "duration": str(duration)}
        self._update_table()

    def update_task(self, name, status, duration):
        """Update an existing task."""
        if name in self.tasks:
            self.tasks[name] = {"status": status, "duration": str(duration)}
            self._update_table()

    def _update_table(self):
        self.table.columns[0]._cells.clear()
        self.table.columns[1]._cells.clear()
        self.table.columns[2]._cells.clear()

        for name, info in self.tasks.items():
            self.table.add_row(name, info["status"], info["duration"])

    def start(self):
        self.live.start()

    def stop(self):
        self.live.stop()

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.stop()


class TaskDashboard:
    """Mini dashboard for long-running or multi-step tasks."""

    def __init__(self, title="RadSim Task", total_steps=100):
        from rich.live import Live
        from rich.progress import (
            BarColumn,
            Progress,
            SpinnerColumn,
            TaskProgressColumn,
            TextColumn,
            TimeElapsedColumn,
        )

        _ensure_mascot_spinner()
        self.title = title
        self.progress = Progress(
            SpinnerColumn(spinner_name="mascot", style="primary"),
            TextColumn("[primary]{task.description}"),
            BarColumn(complete_style="primary", finished_style="success"),
            TaskProgressColumn(),
            TextColumn("[muted]({task.completed}/{task.total})[/muted]"),
            TimeElapsedColumn(),
            console=_get_console(),
        )
        self.task_id = self.progress.add_task("Initializing...", total=total_steps)
        self.extra_info = []
        self.live = Live(self._build_panel(), console=_get_console(), refresh_per_second=4, transient=True)

    def _build_panel(self):
        from rich.console import Group
        from rich.panel import Panel
        from rich.text import Text

        content = [self.progress]
        if self.extra_info:
            content.append(Text(""))
            content.extend([Text(line, style="muted") for line in self.extra_info])
            content.append(Text("\nPress [Ctrl+C] to cancel", style="dim"))

        group = Group(*content)
        return Panel(group, title=f" RadSim: {self.title} ", border_style="primary", expand=False)

    def update(self, advance=0, description=None, info=None):
        if description:
            self.progress.update(self.task_id, description=description)
        if advance:
            self.progress.update(self.task_id, advance=advance)
        if info is not None:
            self.extra_info = info
        self.live.update(self._build_panel())

    def start(self):
        self.live.start()

    def stop(self):
        self.live.stop()

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.stop()
