"""Ghostty-grade TrueColor banner and kinetic boot animation engine for RadSim.

Combines:
- The faceted origami-prism Cloaked Agent emblem (stored in
  radsim/assets/radsim_emblem.png and docs/assets/radsim_emblem.jpg), rendered
  at full crisp resolution via the Kitty Graphics Protocol on Ghostty, Kitty,
  and WezTerm, with a zero-dependency 14x12 TrueColor half-block (▀/▄/█) pixel
  matrix fallback for all other terminals.
- A 6-row architectural beveled RADSIM wordmark with 3D recessed shadow depth.
- Ghostty DEC 2026 Synchronized Output (\x1b[?2026h ... \x1b[?2026l) for tear-free
  60fps framing, live Omarchy desktop palette sync, and brushed-metal specular sweep.
"""

from __future__ import annotations

import base64
import math
import os
import sys
import time
from pathlib import Path

from .terminal import supports_color
from .theme import load_active_animation_level, load_active_palette

# Ghostty / modern terminal Synchronized Output (DEC private mode 2026)
_SYNC_BEGIN = "\x1b[?2026h"
_SYNC_END = "\x1b[?2026l"
_HIDE_CURSOR = "\x1b[?25l"
_SHOW_CURSOR = "\x1b[?25h"
_RESET = "\x1b[0m"

_EMBLEM_PNG_PATH = Path(__file__).resolve().parent / "assets" / "radsim_emblem.png"
_KITTY_CHUNK_SIZE = 4096

# 14x12 TrueColor pixel matrix compiled from radsim/assets/radsim_emblem.png
# (Cloaked Prism Agent emblem). Each cell is None (transparent) or (R, G, B).
# Rendered as 6 terminal rows using Unicode half-blocks (▀ / ▄ / █) with 24-bit FG+BG RGB
# on terminals without Kitty Graphics Protocol support.
_N = None
EMBLEM_PIXELS: tuple[tuple[tuple[int, int, int] | None, ...], ...] = (
    (_N, _N, _N, _N, _N, (105, 197, 244), (97, 194, 244), (109, 153, 238), (116, 155, 235), _N, _N, _N, _N, _N),
    (_N, _N, _N, (95, 197, 240), (97, 195, 244), (94, 195, 244), (95, 195, 245), (109, 152, 239), (114, 154, 239), (115, 154, 237), (121, 148, 230), _N, _N, _N),
    (_N, _N, _N, (75, 225, 251), (87, 200, 246), (92, 193, 244), (212, 246, 255), (212, 246, 255), (112, 152, 240), (119, 148, 237), (138, 130, 229), _N, _N, _N),
    (_N, _N, (93, 221, 245), (72, 224, 252), (96, 199, 224), (105, 192, 229), (122, 206, 250), (132, 168, 244), (123, 155, 226), (134, 138, 215), (145, 124, 229), (160, 134, 225), _N, _N),
    (_N, _N, (79, 222, 250), (86, 198, 240), (17, 20, 30), (17, 20, 30), (17, 20, 30), (17, 20, 30), (17, 20, 30), (17, 20, 30), (158, 132, 232), (165, 127, 228), _N, _N),
    (_N, _N, (91, 202, 237), (64, 152, 224), (17, 20, 30), (86, 236, 255), (17, 20, 30), (17, 20, 30), (86, 236, 255), (17, 20, 30), (146, 118, 224), (164, 125, 225), _N, _N),
    (_N, (95, 182, 228), (82, 166, 229), (56, 105, 147), (17, 20, 30), (72, 224, 252), (17, 20, 30), (17, 20, 30), (72, 224, 252), (17, 20, 30), (96, 79, 144), (149, 116, 223), (157, 123, 222), _N),
    (_N, _N, (90, 169, 233), (81, 150, 210), (17, 20, 30), (17, 20, 30), (17, 20, 30), (17, 20, 30), (17, 20, 30), (17, 20, 30), (138, 109, 204), (156, 122, 225), _N, _N),
    (_N, (81, 223, 248), (72, 198, 237), (78, 157, 223), (82, 168, 238), (20, 24, 36), (17, 20, 30), (17, 20, 30), (20, 24, 36), (156, 128, 232), (142, 108, 214), (176, 126, 225), (200, 148, 235), _N),
    ((114, 221, 240), (77, 223, 248), (76, 221, 249), (80, 215, 250), (100, 164, 235), (102, 147, 229), (118, 168, 248), (128, 140, 236), (123, 117, 219), (148, 124, 224), (197, 143, 235), (198, 142, 235), (198, 146, 234), (194, 157, 226)),
    (_N, _N, (101, 220, 245), (87, 216, 249), (92, 198, 247), (113, 160, 240), (114, 157, 238), (116, 127, 226), (132, 128, 227), (184, 139, 234), (200, 150, 235), (202, 159, 235), _N, _N),
    (_N, _N, _N, _N, _N, (114, 158, 235), (115, 157, 236), (113, 127, 223), (128, 131, 223), _N, _N, _N, _N, _N),
)

EMBLEM_WIDTH = len(EMBLEM_PIXELS[0])
EMBLEM_ROWS = len(EMBLEM_PIXELS) // 2  # 6 terminal rows
_GAP_WIDTH = 3

# 6-row architectural beveled RADSIM wordmark paired beside the Nano Banana emblem.
RADSIM_WORDMARK_LINES = (
    "██████╗  █████╗ ██████╗ ███████╗██╗███╗   ███╗",
    "██╔══██╗██╔══██╗██╔══██╗██╔════╝██║████╗ ████║",
    "██████╔╝███████║██║  ██║███████╗██║██╔████╔██║",
    "██╔══██╗██╔══██╗██║  ██║╚════██║██║██║╚██╔╝██║",
    "██║  ██║██║  ██║██████╔╝███████║██║██║ ╚═╝ ██║",
    "╚═╝  ╚═╝╚═╝  ╚═╝╚═════╝ ╚══════╝╚═╝╚═╝     ╚═╝",
)

# Plain Unicode silhouette for tests and non-TrueColor fallback
RADSIM_BANNER_LINES = tuple(
    "".join(
        "█" if (EMBLEM_PIXELS[r * 2][c] and EMBLEM_PIXELS[r * 2 + 1][c])
        else ("▀" if EMBLEM_PIXELS[r * 2][c] else ("▄" if EMBLEM_PIXELS[r * 2 + 1][c] else " "))
        for c in range(EMBLEM_WIDTH)
    )
    + (" " * _GAP_WIDTH)
    + RADSIM_WORDMARK_LINES[r]
    for r in range(EMBLEM_ROWS)
)

BANNER_WIDTH = max(len(line) for line in RADSIM_BANNER_LINES)
BANNER_HEIGHT = len(RADSIM_BANNER_LINES)

_FACE_GLYPHS = frozenset("█")
_SHADOW_GLYPHS = frozenset("╔╗╚╝═║")
_EMBLEM_CORE = (6.5, 5.5)  # Center coordinate between the agent's glowing cyan eyes


def supports_kitty_graphics() -> bool:
    """Return True when the terminal supports Kitty Graphics Protocol inline PNGs."""
    if not supports_color() or not sys.stdout.isatty():
        return False
    if os.environ.get("TMUX") or os.environ.get("STY"):
        return False
    if not _EMBLEM_PNG_PATH.is_file():
        return False

    term_program = os.environ.get("TERM_PROGRAM", "").lower()
    term = os.environ.get("TERM", "").lower()
    if term_program in ("ghostty", "kitty", "wezterm"):
        return True
    if "ghostty" in term or "kitty" in term:
        return True
    return bool(os.environ.get("GHOSTTY_RESOURCES_DIR") or os.environ.get("KITTY_WINDOW_ID"))


def _build_kitty_graphics_sequence(
    png_bytes: bytes,
    *,
    rows: int = BANNER_HEIGHT,
) -> str:
    """Encode PNG bytes into a chunked Kitty Graphics Protocol display sequence."""
    payload = base64.b64encode(png_bytes).decode("ascii")
    if not payload:
        return ""

    chunks = [
        payload[i : i + _KITTY_CHUNK_SIZE]
        for i in range(0, len(payload), _KITTY_CHUNK_SIZE)
    ]
    parts: list[str] = []
    last_idx = len(chunks) - 1
    for idx, chunk in enumerate(chunks):
        more = 1 if idx < last_idx else 0
        if idx == 0:
            parts.append(f"\x1b_Ga=T,f=100,r={rows},C=1,q=2,m={more};{chunk}\x1b\\")
        else:
            parts.append(f"\x1b_Gm={more};{chunk}\x1b\\")
    return "".join(parts)


def _render_kitty_emblem_overlay(total_lines: int, *, col_offset: int = 3) -> str:
    """Return escape sequence that places the crisp HD emblem PNG in the banner slot."""
    try:
        png_bytes = _EMBLEM_PNG_PATH.read_bytes()
    except OSError:
        return ""
    graphics = _build_kitty_graphics_sequence(png_bytes, rows=BANNER_HEIGHT)
    if not graphics:
        return ""
    col_move = f"\x1b[{col_offset}C" if col_offset > 0 else ""
    return f"\x1b[{total_lines}A\r{col_move}{graphics}\x1b[{total_lines}B\r"


def supports_truecolor() -> bool:
    """Return True when the terminal advertises 24-bit TrueColor (Ghostty, etc.)."""
    if not supports_color():
        return False
    colorterm = os.environ.get("COLORTERM", "").lower()
    term_program = os.environ.get("TERM_PROGRAM", "").lower()
    term = os.environ.get("TERM", "").lower()
    if colorterm in ("truecolor", "24bit"):
        return True
    if term_program in ("ghostty", "wezterm", "iterm.app", "vscode", "alacritty", "kitty"):
        return True
    if "ghostty" in term or "kitty" in term or "256color" in term or "direct" in term:
        return True
    return True


def _hex_to_rgb(hex_color: str, fallback: tuple[int, int, int]) -> tuple[int, int, int]:
    """Parse '#RRGGBB' into an (r, g, b) tuple."""
    if not isinstance(hex_color, str):
        return fallback
    raw = hex_color.strip().lstrip("#")
    if len(raw) != 6:
        return fallback
    try:
        return int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16)
    except ValueError:
        return fallback


def _lerp_rgb(
    a: tuple[int, int, int],
    b: tuple[int, int, int],
    t: float,
) -> tuple[int, int, int]:
    """Linearly interpolate two RGB colors with t clamped to [0, 1]."""
    t = max(0.0, min(1.0, t))
    return (
        int(round(a[0] + (b[0] - a[0]) * t)),
        int(round(a[1] + (b[1] - a[1]) * t)),
        int(round(a[2] + (b[2] - a[2]) * t)),
    )


def _scale_rgb(rgb: tuple[int, int, int], factor: float) -> tuple[int, int, int]:
    """Scale brightness of an RGB color, clamping each channel to [0, 255]."""
    return (
        max(0, min(255, int(round(rgb[0] * factor)))),
        max(0, min(255, int(round(rgb[1] * factor)))),
        max(0, min(255, int(round(rgb[2] * factor)))),
    )


def _fg(rgb: tuple[int, int, int]) -> str:
    return f"\x1b[38;2;{rgb[0]};{rgb[1]};{rgb[2]}m"


def _bg(rgb: tuple[int, int, int]) -> str:
    return f"\x1b[48;2;{rgb[0]};{rgb[1]};{rgb[2]}m"


def _active_rgb_palette() -> dict[str, tuple[int, int, int]]:
    """Resolve current RadSim/Omarchy theme colors as RGB tuples."""
    palette = load_active_palette()["colors"]
    primary = _hex_to_rgb(palette.get("primary", "#4CC2FF"), (76, 194, 255))
    accent = _hex_to_rgb(palette.get("accent", "#B884E6"), (184, 132, 230))
    muted = _hex_to_rgb(palette.get("muted", "#8B92A0"), (139, 146, 160))
    success = _hex_to_rgb(palette.get("success", "#6DB876"), (109, 184, 118))
    warning = _hex_to_rgb(palette.get("warning", "#E6AA42"), (230, 170, 66))
    error = _hex_to_rgb(palette.get("error", "#E85D68"), (232, 93, 104))
    subtle = _hex_to_rgb(palette.get("subtle", "#24272F"), (36, 39, 47))
    return {
        "primary": primary,
        "accent": accent,
        "muted": muted,
        "success": success,
        "warning": warning,
        "error": error,
        "subtle": subtle,
        "white": (245, 248, 255),
    }


def _ease_out_cubic(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1.0 - (1.0 - t) ** 3


def _apply_emblem_pixel_lighting(
    pixel: tuple[int, int, int] | None,
    x: int,
    y: int,
    *,
    emblem_radius: float | None,
    sheen_center: float | None,
    colors: dict[str, tuple[int, int, int]],
) -> tuple[int, int, int] | None:
    """Apply radial core-ignition reveal and diagonal specular sheen to one emblem pixel."""
    if pixel is None:
        return None

    white = colors["white"]
    rgb = pixel

    if emblem_radius is not None:
        dist = math.hypot(x - _EMBLEM_CORE[0], y - _EMBLEM_CORE[1])
        if dist > emblem_radius:
            return None
        edge = emblem_radius - dist
        if edge < 1.8:
            flash = 1.0 - (edge / 1.8)
            rgb = _lerp_rgb(rgb, white, flash * 0.72)

    if sheen_center is not None:
        diag_pos = x - (y * 0.5) * 1.4
        delta = abs(diag_pos - sheen_center)
        if delta < 7.0:
            intensity = math.exp(-((delta / 3.0) ** 2))
            rgb = _lerp_rgb(rgb, white, intensity * 0.78)

    return rgb


def _render_emblem_row(
    row_idx: int,
    colors: dict[str, tuple[int, int, int]],
    *,
    emblem_radius: float | None,
    sheen_center: float | None,
    truecolor: bool,
) -> str:
    """Render one terminal row (2 pixel rows) of the Nano Banana faceted R emblem."""
    top_y = row_idx * 2
    bot_y = top_y + 1
    parts: list[str] = []

    for x in range(EMBLEM_WIDTH):
        top_rgb = _apply_emblem_pixel_lighting(
            EMBLEM_PIXELS[top_y][x],
            x,
            top_y,
            emblem_radius=emblem_radius,
            sheen_center=sheen_center,
            colors=colors,
        )
        bot_rgb = _apply_emblem_pixel_lighting(
            EMBLEM_PIXELS[bot_y][x],
            x,
            bot_y,
            emblem_radius=emblem_radius,
            sheen_center=sheen_center,
            colors=colors,
        )

        if not truecolor:
            if top_rgb and bot_rgb:
                parts.append("█")
            elif top_rgb:
                parts.append("▀")
            elif bot_rgb:
                parts.append("▄")
            else:
                parts.append(" ")
            continue

        if top_rgb is None and bot_rgb is None:
            parts.append(_RESET + " ")
        elif top_rgb is not None and bot_rgb is not None:
            if top_rgb == bot_rgb:
                parts.append(_RESET + _fg(top_rgb) + "█")
            else:
                parts.append(_fg(top_rgb) + _bg(bot_rgb) + "▀")
        elif top_rgb is not None:
            parts.append(_RESET + _fg(top_rgb) + "▀")
        else:
            parts.append(_RESET + _fg(bot_rgb) + "▄")

    if truecolor:
        parts.append(_RESET)
    return "".join(parts)


def _render_wordmark_row(
    row_idx: int,
    colors: dict[str, tuple[int, int, int]],
    *,
    reveal_col: float | None = None,
    sheen_center: float | None = None,
    truecolor: bool = True,
) -> str:
    """Render one terminal row of the architectural beveled RADSIM wordmark."""
    primary = colors["primary"]
    accent = colors["accent"]
    white = colors["white"]
    wordmark_start = EMBLEM_WIDTH + _GAP_WIDTH
    wordmark_width = max(len(RADSIM_WORDMARK_LINES[0]) - 1, 1)
    height = max(BANNER_HEIGHT - 1, 1)
    row_lift = 1.08 - 0.16 * (row_idx / height)

    chunks: list[str] = []
    wordmark = RADSIM_WORDMARK_LINES[row_idx]
    for w_col, ch in enumerate(wordmark):
        global_col = wordmark_start + w_col
        if ch == " ":
            chunks.append(" ")
            continue

        if reveal_col is not None:
            dist = global_col - reveal_col
            if dist > 2.2:
                chunks.append(" ")
                continue
            if dist > 1.0:
                ch_out = "░" if ch in _FACE_GLYPHS else "·"
                if truecolor:
                    glow = _lerp_rgb(primary, white, 0.55)
                    chunks.append(_fg(_scale_rgb(glow, 0.6)) + ch_out)
                else:
                    chunks.append(ch_out)
                continue
            if dist > 0.0:
                ch_out = "▓" if ch in _FACE_GLYPHS else ch
                if truecolor:
                    glow = _lerp_rgb(primary, white, 0.8)
                    chunks.append(_fg(glow) + ch_out)
                else:
                    chunks.append(ch_out)
                continue

        if not truecolor:
            chunks.append(ch)
            continue

        t = w_col / wordmark_width
        base_rgb = _lerp_rgb(primary, accent, t)

        if ch in _SHADOW_GLYPHS:
            rgb = _scale_rgb(base_rgb, 0.40)
        else:
            rgb = _scale_rgb(base_rgb, row_lift)

        if sheen_center is not None:
            diag_pos = global_col - row_idx * 1.4
            delta = abs(diag_pos - sheen_center)
            if delta < 7.0:
                intensity = math.exp(-((delta / 3.1) ** 2))
                if ch in _SHADOW_GLYPHS:
                    rgb = _lerp_rgb(rgb, base_rgb, intensity * 0.65)
                else:
                    rgb = _lerp_rgb(rgb, white, intensity * 0.82)

        chunks.append(_fg(rgb) + ch)

    if truecolor:
        chunks.append(_RESET)
    return "".join(chunks)


def _render_banner_frame(
    colors: dict[str, tuple[int, int, int]],
    *,
    reveal_col: float | None = None,
    emblem_glow: float = 1.0,
    sheen_center: float | None = None,
    truecolor: bool = True,
    blank_emblem: bool = False,
) -> list[str]:
    """Render one unified frame of the Cloaked Prism Agent emblem + beveled RADSIM wordmark."""
    max_emblem_radius = 12.0
    emblem_radius = None if emblem_glow >= 1.0 else max(0.8, emblem_glow * max_emblem_radius)

    rendered_lines: list[str] = []
    for row_idx in range(BANNER_HEIGHT):
        emblem_part = (
            " " * EMBLEM_WIDTH
            if blank_emblem
            else _render_emblem_row(
                row_idx,
                colors,
                emblem_radius=emblem_radius,
                sheen_center=sheen_center,
                truecolor=truecolor,
            )
        )
        wordmark_part = _render_wordmark_row(
            row_idx,
            colors,
            reveal_col=reveal_col,
            sheen_center=sheen_center,
            truecolor=truecolor,
        )
        rendered_lines.append("  " + emblem_part + (" " * _GAP_WIDTH) + wordmark_part)

    return rendered_lines


def _render_hairline(
    colors: dict[str, tuple[int, int, int]],
    progress: float = 1.0,
    *,
    truecolor: bool = True,
) -> str:
    """Render a center-expanding hairline divider with a luminous diamond center."""
    total_arm = 30
    arm = max(0, min(total_arm, int(round(total_arm * _ease_out_cubic(progress)))))
    pad = " " * (total_arm - arm)
    if not truecolor:
        return f"  {pad}{'─' * arm} ◈ {'─' * arm}"

    primary = colors["primary"]
    accent = colors["accent"]
    muted = colors["muted"]
    white = colors["white"]

    parts = ["  ", pad]
    for i in range(arm):
        frac = (i + 1) / max(arm, 1)
        rgb = _lerp_rgb(_scale_rgb(muted, 0.45), primary, frac * 0.85)
        parts.append(_fg(rgb) + "─")
    parts.append(" " + _fg(_lerp_rgb(primary, white, 0.45)) + "◈" + " ")
    for i in range(arm):
        frac = 1.0 - (i / max(arm, 1))
        rgb = _lerp_rgb(_scale_rgb(muted, 0.45), accent, frac * 0.85)
        parts.append(_fg(rgb) + "─")
    parts.append(_RESET)
    return "".join(parts)


def _write_frame_in_place(lines: list[str], *, move_up: int = 0) -> None:
    """Atomically paint a frame using Ghostty's DEC 2026 synchronized output."""
    buf = [_SYNC_BEGIN]
    if move_up > 0:
        buf.append(f"\x1b[{move_up}A")
    for line in lines:
        buf.append(f"\r\x1b[2K{line}\n")
    buf.append(_SYNC_END)
    sys.stdout.write("".join(buf))
    sys.stdout.flush()


def _write_wordmark_frame_in_place(
    wordmark_lines: list[str],
    hairline: str,
    *,
    move_up: int,
) -> None:
    """Update only the RADSIM wordmark and hairline while leaving the HD emblem untouched."""
    wordmark_col = 2 + EMBLEM_WIDTH + _GAP_WIDTH + 1  # 1-based terminal column
    buf = [_SYNC_BEGIN, f"\x1b[{move_up}A"]
    for line in wordmark_lines:
        buf.append(f"\x1b[{wordmark_col}G\x1b[K{line}\n")
    buf.append(f"\r\x1b[2K{hairline}\n")
    buf.append(_SYNC_END)
    sys.stdout.write("".join(buf))
    sys.stdout.flush()


def _format_telemetry_lines(
    provider: str,
    model: str,
    version: str,
    *,
    cwd_display: str,
    branch: str | None,
    reasoning_effort: str | None,
    security_level: str | None,
    omarchy_theme: str | None,
    skill_count: int,
    colors: dict[str, tuple[int, int, int]],
    truecolor: bool,
) -> list[str]:
    """Build one minimal, centered metadata line beneath the hairline divider."""
    width = 63  # Matches the 30 + 3 + 30 hairline divider above
    place = f"{cwd_display} ({branch})" if branch else cwd_display
    effort = reasoning_effort if reasoning_effort and reasoning_effort != "none" else None

    plain_parts = [model]
    if effort:
        plain_parts.append(effort)
    plain_parts.append(place)
    plain_line = " · ".join(plain_parts)
    pad = " " * max(0, (width - len(plain_line)) // 2)

    if not truecolor:
        return [f"  {pad}{plain_line}"]

    w = _fg(_lerp_rgb(colors["white"], colors["primary"], 0.25))
    m = _fg(colors["muted"])
    d = _fg(_scale_rgb(colors["muted"], 0.62))
    r = _RESET
    dot = f"{d} · {r}"

    styled_parts = [f"{w}{model}{r}"]
    if effort:
        styled_parts.append(f"{m}{effort}{r}")
    styled_parts.append(f"{d}{place}{r}")

    return [f"  {pad}{dot.join(styled_parts)}"]


def render_boot_banner(
    provider: str,
    model: str,
    version: str,
    *,
    cwd_display: str,
    branch: str | None = None,
    reasoning_effort: str | None = None,
    security_level: str | None = None,
    omarchy_theme: str | None = None,
    skill_count: int = 0,
    animated: bool = True,
) -> None:
    """Render the Cloaked Prism Agent emblem + RADSIM wordmark Ghostty animation."""
    truecolor = supports_truecolor()
    kitty_graphics = truecolor and supports_kitty_graphics()
    animation_level = load_active_animation_level()
    run_animation = animated and animation_level == "full" and supports_color()
    colors = _active_rgb_palette()
    total_lines = BANNER_HEIGHT + 1  # 6 banner rows + 1 hairline row

    sys.stdout.write("\n")

    if run_animation:
        wordmark_start = EMBLEM_WIDTH + _GAP_WIDTH
        sys.stdout.write(_HIDE_CURSOR)
        sys.stdout.flush()
        try:
            if kitty_graphics:
                # Paint reserved banner canvas and place crisp HD agent PNG once
                initial_frame = _render_banner_frame(
                    colors,
                    reveal_col=0.0,
                    emblem_glow=1.0,
                    truecolor=truecolor,
                    blank_emblem=True,
                )
                initial_frame.append(_render_hairline(colors, progress=0.0, truecolor=truecolor))
                _write_frame_in_place(initial_frame, move_up=0)
                overlay = _render_kitty_emblem_overlay(total_lines)
                if overlay:
                    sys.stdout.write(_SYNC_BEGIN + overlay + _SYNC_END)
                    sys.stdout.flush()

                # Stage 2: Kinetic shutter materialize across RADSIM (15 frames, ~270ms)
                for step in range(15):
                    frac = _ease_out_cubic((step + 1) / 15)
                    reveal = wordmark_start + frac * (BANNER_WIDTH - wordmark_start + 3)
                    wm_rows = [
                        _render_wordmark_row(r, colors, reveal_col=reveal, truecolor=truecolor)
                        for r in range(BANNER_HEIGHT)
                    ]
                    hairline = _render_hairline(colors, progress=frac * 0.65, truecolor=truecolor)
                    _write_wordmark_frame_in_place(wm_rows, hairline, move_up=total_lines)
                    time.sleep(0.018)

                # Stage 3: Diagonal specular sheen across RADSIM (18 frames, ~320ms)
                for step in range(18):
                    frac = (step + 1) / 18
                    sheen = wordmark_start - 4.0 + frac * (BANNER_WIDTH - wordmark_start + 16.0)
                    hairline_prog = min(1.0, 0.65 + frac * 0.55)
                    wm_rows = [
                        _render_wordmark_row(r, colors, sheen_center=sheen, truecolor=truecolor)
                        for r in range(BANNER_HEIGHT)
                    ]
                    hairline = _render_hairline(colors, progress=hairline_prog, truecolor=truecolor)
                    _write_wordmark_frame_in_place(wm_rows, hairline, move_up=total_lines)
                    time.sleep(0.018)

                # Final crisp settled wordmark + hairline beside the HD agent PNG
                final_wm = [
                    _render_wordmark_row(r, colors, truecolor=truecolor)
                    for r in range(BANNER_HEIGHT)
                ]
                final_hairline = _render_hairline(colors, progress=1.0, truecolor=truecolor)
                _write_wordmark_frame_in_place(final_wm, final_hairline, move_up=total_lines)
            else:
                first_paint = True

                # Stage 1: Prism radial core ignition (10 frames, ~180ms)
                for step in range(10):
                    glow = _ease_out_cubic((step + 1) / 10)
                    frame = _render_banner_frame(
                        colors,
                        reveal_col=0.0,
                        emblem_glow=glow,
                        truecolor=truecolor,
                    )
                    frame.append(_render_hairline(colors, progress=0.0, truecolor=truecolor))
                    _write_frame_in_place(frame, move_up=0 if first_paint else total_lines)
                    first_paint = False
                    time.sleep(0.018)

                # Stage 2: Kinetic shutter materialize across RADSIM (15 frames, ~270ms)
                for step in range(15):
                    frac = _ease_out_cubic((step + 1) / 15)
                    reveal = wordmark_start + frac * (BANNER_WIDTH - wordmark_start + 3)
                    frame = _render_banner_frame(
                        colors,
                        reveal_col=reveal,
                        emblem_glow=1.0,
                        truecolor=truecolor,
                    )
                    frame.append(_render_hairline(colors, progress=frac * 0.65, truecolor=truecolor))
                    _write_frame_in_place(frame, move_up=total_lines)
                    time.sleep(0.018)

                # Stage 3: Unified diagonal specular sheen across emblem + wordmark (18 frames, ~320ms)
                for step in range(18):
                    frac = (step + 1) / 18
                    sheen = -6.0 + frac * (BANNER_WIDTH + 18.0)
                    hairline_prog = min(1.0, 0.65 + frac * 0.55)
                    frame = _render_banner_frame(
                        colors,
                        reveal_col=None,
                        emblem_glow=1.0,
                        sheen_center=sheen,
                        truecolor=truecolor,
                    )
                    frame.append(_render_hairline(colors, progress=hairline_prog, truecolor=truecolor))
                    _write_frame_in_place(frame, move_up=total_lines)
                    time.sleep(0.018)

                # Final crisp settled frame
                final_frame = _render_banner_frame(colors, emblem_glow=1.0, truecolor=truecolor)
                final_frame.append(_render_hairline(colors, progress=1.0, truecolor=truecolor))
                _write_frame_in_place(final_frame, move_up=total_lines)
        finally:
            sys.stdout.write(_SHOW_CURSOR)
            sys.stdout.flush()
    else:
        final_frame = _render_banner_frame(
            colors,
            emblem_glow=1.0,
            truecolor=truecolor,
            blank_emblem=kitty_graphics,
        )
        final_frame.append(_render_hairline(colors, progress=1.0, truecolor=truecolor))
        for line in final_frame:
            sys.stdout.write(f"{line}\n")
        if kitty_graphics:
            overlay = _render_kitty_emblem_overlay(total_lines)
            if overlay:
                sys.stdout.write(overlay)
        sys.stdout.flush()

    sys.stdout.write("\n")
    sys.stdout.flush()


def render_compact_gradient_wordmark() -> str:
    """Return a crisp 1-line TrueColor '◈ RADSIM' mark for compact/quiet mode."""
    if not supports_truecolor():
        return "◈ RADSIM"
    colors = _active_rgb_palette()
    label = "◈ RADSIM"
    out = []
    for idx, ch in enumerate(label):
        rgb = _lerp_rgb(colors["primary"], colors["accent"], idx / max(len(label) - 1, 1))
        out.append(_fg(rgb) + ch)
    out.append(_RESET)
    return "".join(out)


def render_wave_frame_truecolor(frame: str) -> str:
    """Apply a live primary->accent TrueColor gradient across a wave spinner frame."""
    if not supports_truecolor() or not frame:
        return frame
    colors = _active_rgb_palette()
    out = []
    denom = max(len(frame) - 1, 1)
    for idx, ch in enumerate(frame):
        rgb = _lerp_rgb(colors["primary"], colors["accent"], idx / denom)
        out.append(_fg(rgb) + ch)
    out.append(_RESET)
    return "".join(out)
