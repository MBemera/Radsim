"""Toggleable right-side live Task Bar for RadSim (Ghostty / VT420 DECLRMM).

Uses VT420 Left/Right Margins (DECLRMM: ``\\x1b[?69h`` + ``\\x1b[1;{w}s``) and
DEC 2026 Synchronized Output so normal RadSim conversation, streaming replies,
diffs, and prompts scroll cleanly inside the left pane while a pinned right
panel tracks:

- Active & completed todo items (from ``radsim.todo``) with a progress bar
- Live running and recent tool executions (verb, target, duration, status)
- Background jobs (from ``radsim.background``)

Toggle anytime with ``Ctrl+B`` at the prompt, ``/tasks`` (or ``/sidebar``),
or launch with ``radsim --tasks``. On narrow (<90 cols) or non-TTY terminals,
falls back cleanly to an inline bordered snapshot.
"""

from __future__ import annotations

import atexit
import os
import shutil
import signal
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass

_SYNC_BEGIN = "\x1b[?2026h"
_SYNC_END = "\x1b[?2026l"
_SAVE_CURSOR = "\x1b7"
_RESTORE_CURSOR = "\x1b8"
_DECLRMM_ON = "\x1b[?69h"
_DECLRMM_OFF = "\x1b[?69l"
_RESET = "\x1b[0m"
_BOLD = "\x1b[1m"

MIN_TERMINAL_COLS = 70
MIN_SIDEBAR_WIDTH = 24
MAX_SIDEBAR_WIDTH = 38
MAX_ACTIVITY_ITEMS = 12


@dataclass
class ActivityEntry:
    """One live or completed tool action shown in the sidebar."""

    tool_name: str
    target: str
    status: str  # "running" | "ok" | "fail"
    duration_ms: float | None = None
    started_at: float = 0.0


def _fg(rgb: tuple[int, int, int]) -> str:
    return f"\x1b[38;2;{rgb[0]};{rgb[1]};{rgb[2]}m"


def _lerp_rgb(
    a: tuple[int, int, int], b: tuple[int, int, int], t: float
) -> tuple[int, int, int]:
    t = max(0.0, min(1.0, t))
    return (
        int(round(a[0] + (b[0] - a[0]) * t)),
        int(round(a[1] + (b[1] - a[1]) * t)),
        int(round(a[2] + (b[2] - a[2]) * t)),
    )


def _scale_rgb(rgb: tuple[int, int, int], factor: float) -> tuple[int, int, int]:
    return (
        max(0, min(255, int(round(rgb[0] * factor)))),
        max(0, min(255, int(round(rgb[1] * factor)))),
        max(0, min(255, int(round(rgb[2] * factor)))),
    )


def _truncate(text: str, max_width: int) -> str:
    """Truncate single-line text cleanly to max_width cells."""
    clean = " ".join((text or "").replace("\t", " ").splitlines()).strip()
    if max_width <= 0:
        return ""
    if len(clean) <= max_width:
        return clean
    if max_width == 1:
        return "…"
    return clean[: max_width - 1] + "…"


def _format_duration(duration_ms: float | None) -> str:
    if duration_ms is None:
        return ""
    if duration_ms < 1000:
        return f"{int(round(duration_ms))}ms"
    return f"{duration_ms / 1000:.1f}s"


def _summarize_tool_target(tool_name: str, tool_input: dict | None) -> str:
    """Extract a concise display argument for a tool call."""
    if not isinstance(tool_input, dict):
        return ""
    for key in (
        "file_path",
        "path",
        "directory_path",
        "pattern",
        "command",
        "symbol",
        "url",
        "pod_id",
        "model",
        "name",
        "query",
    ):
        val = tool_input.get(key)
        if isinstance(val, str) and val.strip():
            text = val.strip()
            if "/" in text and key in ("file_path", "path"):
                parts = text.rstrip("/").split("/")
                return "/".join(parts[-2:]) if len(parts) > 1 else parts[-1]
            return text
    if tool_name == "todo_write":
        todos = tool_input.get("todos")
        if isinstance(todos, list):
            return f"{len(todos)} items"
    return ""


def supports_side_panel() -> bool:
    """Return True when the terminal supports VT420 left/right margins (DECLRMM)."""
    if not sys.stdout.isatty():
        return False
    term = os.environ.get("TERM", "").lower()
    if term == "dumb":
        return False
    if os.environ.get("TMUX") or os.environ.get("STY"):
        # tmux/screen do not reliably pass through DECLRMM margins
        return False
    term_program = os.environ.get("TERM_PROGRAM", "").lower()
    if term_program in ("ghostty", "kitty", "wezterm", "iterm.app", "alacritty"):
        return True
    if any(tok in term for tok in ("ghostty", "kitty", "xterm", "wezterm")):
        return True
    return bool(os.environ.get("GHOSTTY_RESOURCES_DIR") or os.environ.get("KITTY_WINDOW_ID"))


class TaskSidebar:
    """Live right-hand task & activity panel with VT420 margin isolation."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._open = False
        self._margins_active = False
        self._turn_state = "ready"  # "ready" | "working"
        self._turn_label = ""
        self._activity: deque[ActivityEntry] = deque(maxlen=MAX_ACTIVITY_ITEMS)
        self._active_tools: dict[str, ActivityEntry] = {}
        self._tool_count = 0
        self._cleanup_registered = False
        self._prev_sigwinch = None

    @property
    def is_open(self) -> bool:
        return self._open

    def compute_layout(self, cols: int | None = None, rows: int | None = None) -> tuple[int, int, int]:
        """Return (main_cols, sidebar_width, rows) for the current terminal size."""
        if cols is None or rows is None:
            size = shutil.get_terminal_size((100, 30))
            cols = cols or size.columns
            rows = rows or size.lines
        sidebar_width = max(MIN_SIDEBAR_WIDTH, min(MAX_SIDEBAR_WIDTH, cols // 3))
        main_cols = max(40, cols - sidebar_width - 1)
        return main_cols, sidebar_width, max(10, rows)

    def _register_cleanup(self) -> None:
        if self._cleanup_registered:
            return
        atexit.register(self.close)
        if hasattr(signal, "SIGWINCH") and threading.current_thread() is threading.main_thread():
            try:
                self._prev_sigwinch = signal.getsignal(signal.SIGWINCH)
                signal.signal(signal.SIGWINCH, self._handle_sigwinch)
            except (ValueError, OSError):
                pass
        self._cleanup_registered = True

    def _handle_sigwinch(self, signum, frame) -> None:
        if callable(self._prev_sigwinch):
            try:
                self._prev_sigwinch(signum, frame)
            except Exception:
                pass
        if self._open:
            self.refresh()

    def open(self) -> tuple[bool, str]:
        """Open the right-side task bar. Returns (opened_as_sidebar, status_message)."""
        with self._lock:
            self._register_cleanup()
            size = shutil.get_terminal_size((100, 30))
            if not supports_side_panel() or size.columns < MIN_TERMINAL_COLS:
                self._open = False
                return (
                    False,
                    f"Terminal is {size.columns} cols (need >={MIN_TERMINAL_COLS} on a TTY for pinned side bar).",
                )
            self._open = True
            self._paint_pinned(size.columns, size.lines)
            return True, "Task bar opened on the right (Ctrl+B or /tasks to close)."

    def close(self) -> None:
        """Close the right-side task bar and restore full terminal width."""
        with self._lock:
            was_active = self._margins_active or self._open
            self._open = False
            if not was_active or not sys.stdout.isatty():
                self._margins_active = False
                return
            size = shutil.get_terminal_size((100, 30))
            main_cols, sidebar_width, rows = self.compute_layout(size.columns, size.lines)
            start_col = main_cols + 1
            blank = " " * (sidebar_width + 1)
            buf = [_SYNC_BEGIN, _SAVE_CURSOR, _DECLRMM_OFF]
            for row in range(1, rows + 1):
                buf.append(f"\x1b[{row};{start_col}H{_RESET}{blank}")
            buf.append(_RESTORE_CURSOR)
            buf.append(_SYNC_END)
            try:
                sys.stdout.write("".join(buf))
                sys.stdout.flush()
            except OSError:
                pass
            self._margins_active = False

    def toggle(self) -> tuple[bool, str]:
        """Toggle the right-side task bar open or closed."""
        with self._lock:
            if self._open:
                self.close()
                return False, "Task bar closed."
            return self.open()

    def clear_activity(self) -> None:
        """Clear recent tool activity entries."""
        with self._lock:
            self._activity.clear()
            self._active_tools.clear()
            self._tool_count = 0
        self.refresh()

    def on_turn_start(self, user_input: str = "") -> None:
        with self._lock:
            self._turn_state = "working"
            self._turn_label = _truncate(user_input, 28)
        self.refresh()

    def on_turn_end(self) -> None:
        with self._lock:
            self._turn_state = "ready"
            self._active_tools.clear()
        self.refresh()

    def on_tool_start(self, tool_id: str, tool_name: str, tool_input: dict | None = None) -> None:
        with self._lock:
            entry = ActivityEntry(
                tool_name=tool_name,
                target=_summarize_tool_target(tool_name, tool_input),
                status="running",
                started_at=time.monotonic(),
            )
            self._active_tools[tool_id] = entry
        self.refresh()

    def on_tool_finish(
        self,
        tool_id: str,
        tool_name: str,
        *,
        success: bool,
        duration_ms: float,
        tool_input: dict | None = None,
    ) -> None:
        with self._lock:
            active = self._active_tools.pop(tool_id, None)
            target = active.target if active else _summarize_tool_target(tool_name, tool_input)
            self._activity.appendleft(
                ActivityEntry(
                    tool_name=tool_name,
                    target=target,
                    status="ok" if success else "fail",
                    duration_ms=duration_ms,
                )
            )
            self._tool_count += 1
        self.refresh()

    def on_todos_changed(self) -> None:
        self.refresh()

    def refresh(self) -> None:
        """Repaint the pinned sidebar if it is currently open."""
        with self._lock:
            if not self._open or not sys.stdout.isatty():
                return
            size = shutil.get_terminal_size((100, 30))
            if size.columns < MIN_TERMINAL_COLS:
                return
            self._paint_pinned(size.columns, size.lines)

    def _snapshot_todos(self) -> list[dict]:
        try:
            from .todo import get_tracker

            data = get_tracker().read()
            return list(data.get("todos") or [])
        except Exception:
            return []

    def _snapshot_jobs(self) -> list[dict]:
        try:
            from .background import get_job_manager

            manager = get_job_manager()
            jobs = manager.list_jobs() if hasattr(manager, "list_jobs") else []
            return list(jobs)[:4]
        except Exception:
            return []

    def _palette(self) -> dict[str, tuple[int, int, int]]:
        try:
            from .banner import _active_rgb_palette

            return _active_rgb_palette()
        except Exception:
            return {
                "primary": (76, 194, 255),
                "accent": (184, 132, 230),
                "muted": (139, 146, 160),
                "success": (109, 184, 118),
                "warning": (230, 170, 66),
                "error": (232, 93, 104),
                "subtle": (36, 39, 47),
                "white": (245, 248, 255),
            }

    def render_lines(self, width: int, max_rows: int) -> list[str]:
        """Build exact-width styled sidebar rows (each prefixed with a left hairline)."""
        from .theme import TOOL_VERBS

        colors = self._palette()
        inner = max(16, width - 3)  # "│ " (2 cols) + inner + 1 col right pad

        border_c = _fg(_scale_rgb(colors["muted"], 0.38))
        primary_c = _fg(colors["primary"])
        accent_c = _fg(colors["accent"])
        white_c = _fg(_lerp_rgb(colors["white"], colors["primary"], 0.2))
        muted_c = _fg(colors["muted"])
        dim_c = _fg(_scale_rgb(colors["muted"], 0.65))
        ok_c = _fg(colors["success"])
        err_c = _fg(colors["error"])
        warn_c = _fg(colors["warning"])
        r = _RESET

        def row(styled: str, visible_len: int) -> str:
            pad = " " * max(0, inner - visible_len)
            return f"{border_c}│{r} {styled}{pad} "

        def rule() -> str:
            return f"{border_c}├{'─' * (width - 1)}{r}"

        def _status_str(item: dict) -> str:
            raw = item.get("status", "pending")
            return raw.value if hasattr(raw, "value") else str(raw)

        todos = self._snapshot_todos()
        jobs = self._snapshot_jobs()
        done_count = sum(1 for item in todos if _status_str(item) == "completed")
        total_count = len(todos)

        lines: list[str] = []

        # 1. Header
        badge = f"{done_count}/{total_count}" if total_count else "idle"
        hint = "Ctrl+B"
        title_plain = f"◈ TASKS  {badge}"
        gap = max(1, inner - len(title_plain) - len(hint))
        lines.append(
            row(
                f"{primary_c}◈{r} {_BOLD}{white_c}TASKS{r}  {muted_c}{badge}{r}"
                + (" " * gap)
                + f"{dim_c}{hint}{r}",
                len(title_plain) + gap + len(hint),
            )
        )

        # 2. Progress bar
        if total_count:
            pct = int(round((done_count / total_count) * 100))
            pct_label = f" {pct:>3}%"
            bar_width = max(8, inner - len(pct_label))
            filled = int(round((done_count / total_count) * bar_width))
            bar_chunks = []
            for idx in range(bar_width):
                if idx < filled:
                    c = _lerp_rgb(colors["primary"], colors["accent"], idx / max(bar_width - 1, 1))
                    bar_chunks.append(_fg(c) + "━")
                else:
                    bar_chunks.append(border_c + "─")
            lines.append(row("".join(bar_chunks) + f"{dim_c}{pct_label}{r}", bar_width + len(pct_label)))
        else:
            lines.append(rule())

        # 3. Worklist (Todo items)
        lines.append(row(f"{dim_c}WORKLIST{r}", 8))
        if not todos:
            msg = "No active tasks yet"
            lines.append(row(f"{dim_c}{msg}{r}", len(msg)))
        else:
            # Show in_progress first, then pending, then recent completed
            ordered = (
                [t for t in todos if _status_str(t) == "in_progress"]
                + [t for t in todos if _status_str(t) == "pending"]
                + [t for t in todos if _status_str(t) == "completed"]
            )
            max_todo_rows = max(4, (max_rows - 10) // 2)
            for item in ordered[:max_todo_rows]:
                status = _status_str(item)
                desc = _truncate(str(item.get("description", "")), inner - 2)
                if status == "in_progress":
                    lines.append(row(f"{primary_c}▶{r} {_BOLD}{white_c}{desc}{r}", 2 + len(desc)))
                elif status == "completed":
                    lines.append(row(f"{ok_c}✓{r} {dim_c}{desc}{r}", 2 + len(desc)))
                else:
                    lines.append(row(f"{dim_c}○{r} {muted_c}{desc}{r}", 2 + len(desc)))
            if len(ordered) > max_todo_rows:
                more = f"+{len(ordered) - max_todo_rows} more"
                lines.append(row(f"{dim_c}  {more}{r}", 2 + len(more)))

        lines.append(row("", 0))

        # 4. Live & Recent Tool Activity
        activity_title = f"ACTIVITY  ({self._tool_count})" if self._tool_count else "ACTIVITY"
        lines.append(row(f"{dim_c}{activity_title}{r}", len(activity_title)))

        running_entries = list(self._active_tools.values())
        recent_entries = list(self._activity)
        all_entries = running_entries + recent_entries

        if not all_entries:
            idle_msg = "Waiting for work…"
            lines.append(row(f"{dim_c}{idle_msg}{r}", len(idle_msg)))
        else:
            remaining_rows = max(2, max_rows - len(lines) - (len(jobs) + 4 if jobs else 3))
            for entry in all_entries[:remaining_rows]:
                verb = TOOL_VERBS.get(entry.tool_name, entry.tool_name.split("_")[0])
                dur = _format_duration(entry.duration_ms)
                prefix_len = 2 + len(verb) + 1
                suffix_len = (1 + len(dur)) if dur else 0
                target_budget = max(4, inner - prefix_len - suffix_len)
                target = _truncate(entry.target or entry.tool_name, target_budget)
                gap_len = max(1, inner - (prefix_len + len(target) + len(dur)))

                if entry.status == "running":
                    icon = f"{warn_c}◌{r}"
                    verb_s = f"{primary_c}{verb}{r}"
                    target_s = f"{white_c}{target}{r}"
                elif entry.status == "ok":
                    icon = f"{ok_c}●{r}"
                    verb_s = f"{accent_c}{verb}{r}"
                    target_s = f"{muted_c}{target}{r}"
                else:
                    icon = f"{err_c}×{r}"
                    verb_s = f"{err_c}{verb}{r}"
                    target_s = f"{muted_c}{target}{r}"

                dur_s = f"{' ' * gap_len}{dim_c}{dur}{r}" if dur else ""
                vis_len = 2 + len(verb) + 1 + len(target) + (gap_len + len(dur) if dur else 0)
                lines.append(row(f"{icon} {verb_s} {target_s}{dur_s}", vis_len))

        # 5. Background jobs (only when present)
        if jobs and len(lines) + 3 < max_rows:
            lines.append(row("", 0))
            lines.append(row(f"{dim_c}BACKGROUND{r}", 10))
            for job in jobs:
                if len(lines) + 2 >= max_rows:
                    break
                name = _truncate(str(job.get("command") or job.get("id", "job")), inner - 3)
                jstatus = str(job.get("status", "running"))
                icon = f"{warn_c}◌{r}" if jstatus == "running" else f"{ok_c}●{r}"
                lines.append(row(f"{icon} {muted_c}{name}{r}", 2 + len(name)))

        # Pad to fill full terminal height cleanly down to the footer
        footer_rows = 2
        while len(lines) < max_rows - footer_rows:
            lines.append(row("", 0))
        lines = lines[: max(1, max_rows - footer_rows)]

        # 6. Footer status line
        lines.append(rule())
        if self._turn_state == "working":
            status_plain = f"● working · {self._turn_label or 'running'}"
            status_plain = _truncate(status_plain, inner)
            lines.append(row(f"{primary_c}●{r} {muted_c}{status_plain[2:]}{r}", len(status_plain)))
        else:
            footer_left = "● ready"
            footer_right = "/tasks"
            fgap = max(1, inner - len(footer_left) - len(footer_right))
            lines.append(
                row(
                    f"{ok_c}●{r} {dim_c}ready{r}{' ' * fgap}{dim_c}{footer_right}{r}",
                    len(footer_left) + fgap + len(footer_right),
                )
            )

        return lines[:max_rows]

    def render_inline_snapshot(self, width: int = 58) -> str:
        """Render a clean inline snapshot for narrow or non-TTY terminals."""
        rows = self.render_lines(width=width, max_rows=18)
        top = f"  ╭{'─' * (width - 1)}╮"
        bottom = f"  ╰{'─' * (width - 1)}╯"
        body = [f"  {line}" for line in rows]
        return "\n".join([top, *body, bottom])

    def _paint_pinned(self, cols: int, rows: int) -> None:
        main_cols, sidebar_width, height = self.compute_layout(cols, rows)
        start_col = main_cols + 1
        panel_lines = self.render_lines(sidebar_width, height)

        buf = [_SYNC_BEGIN, _SAVE_CURSOR, _DECLRMM_OFF]
        for idx, line in enumerate(panel_lines, 1):
            buf.append(f"\x1b[{idx};{start_col}H{_RESET}{line}")
        buf.append(f"{_DECLRMM_ON}\x1b[1;{main_cols}s")
        buf.append(_RESTORE_CURSOR)
        buf.append(_SYNC_END)
        try:
            sys.stdout.write("".join(buf))
            sys.stdout.flush()
            self._margins_active = True
        except OSError:
            pass


_sidebar_singleton: TaskSidebar | None = None


def get_task_sidebar() -> TaskSidebar:
    """Return the process-wide TaskSidebar instance."""
    global _sidebar_singleton
    if _sidebar_singleton is None:
        _sidebar_singleton = TaskSidebar()
    return _sidebar_singleton


def notify_if_open(method: str, *args, **kwargs) -> None:
    """Forward a lifecycle event to the sidebar with near-zero cost when closed."""
    sidebar = _sidebar_singleton
    if sidebar is None:
        return
    getattr(sidebar, method)(*args, **kwargs)
