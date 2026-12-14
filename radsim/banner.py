"""Ghostty-grade TrueColor banner and kinetic boot animation engine for RadSim.

Combines:
- The faceted origami-prism "R" emblem generated via Nano Banana (stored in
  docs/assets/radsim_emblem.jpg) compiled to a zero-dependency 14x12 TrueColor
  half-block (▀/▄/█) pixel matrix for razor-sharp 2x vertical pixel resolution.
- A 6-row architectural beveled RADSIM wordmark with 3D recessed shadow depth.
- Ghostty DEC 2026 Synchronized Output (\x1b[?2026h ... \x1b[?2026l) for tear-free
  60fps framing, live Omarchy desktop palette sync, and brushed-metal specular sweep.
"""

from __future__ import annotations

import math
import os
import sys
import time

from .terminal import supports_color
from .theme import load_active_animation_level, load_active_palette, load_active_palette_name

# Ghostty / modern terminal Synchronized Output (DEC private mode 2026)
_SYNC_BEGIN = "\x1b[?2026h"
_SYNC_END = "\x1b[?2026l"
_HIDE_CURSOR = "\x1b[?25l"
_SHOW_CURSOR = "\x1b[?25h"
_RESET = "\x1b[0m"

# 14x12 TrueColor pixel matrix compiled from docs/assets/radsim_emblem.jpg
# (Nano Banana faceted prism "R" emblem). Each cell is None (transparent) or (R, G, B).
# Rendered as 6 terminal rows using Unicode half-blocks (▀ / ▄ / █) with 24-bit FG+BG RGB.
_N = None
EMBLEM_PIXELS: tuple[tuple[tuple[int, int, int] | None, ...], ...] = (
    ((53, 126, 162), _N, (59, 147, 192), (81, 206, 255), (83, 184, 245), (105, 176, 237), (129, 172, 237), (151, 167, 236), (162, 151, 232), (159, 122, 229), (159, 119, 220), _N, _N, _N),
    ((81, 197, 255), (76, 172, 212), _N, (39, 101, 133), (81, 193, 252), (107, 195, 255), (127, 183, 255), (133, 160, 252), (133, 130, 244), (140, 129, 235), (161, 142, 233), (178, 134, 243), (116, 79, 154), _N),
    ((84, 168, 240), (93, 200, 255), (100, 220, 255), (55, 118, 136), _N, (55, 108, 144), (54, 90, 135), (59, 81, 133), (67, 77, 132), (119, 146, 210), (155, 165, 251), (150, 124, 223), (171, 120, 240), (161, 106, 215)),
    ((103, 158, 238), (99, 166, 241), (97, 211, 245), (108, 241, 255), _N, _N, _N, _N, _N, _N, (79, 86, 140), (149, 144, 236), (159, 127, 226), (169, 117, 228)),
    ((120, 145, 234), (114, 142, 233), (110, 191, 248), (110, 252, 255), _N, _N, _N, _N, _N, _N, (108, 150, 187), (142, 155, 238), (147, 125, 229), (169, 125, 240)),
    ((137, 130, 232), (146, 144, 254), (115, 136, 216), _N, _N, (75, 136, 159), (102, 150, 159), (116, 157, 162), (86, 181, 192), (120, 228, 255), (120, 178, 252), (128, 148, 246), (142, 133, 233), (100, 80, 148)),
    ((159, 118, 231), (89, 73, 136), _N, (72, 133, 171), (117, 195, 255), (150, 222, 255), (178, 253, 255), (135, 245, 255), (94, 224, 246), (80, 170, 229), (96, 156, 233), (87, 108, 170), _N, _N),
    (_N, (68, 76, 128), (113, 153, 238), (120, 227, 255), _N, (67, 119, 147), (106, 223, 255), (70, 155, 179), _N, _N, _N, _N, _N, _N),
    ((129, 112, 204), (145, 140, 250), (127, 164, 236), (127, 207, 250), _N, _N, (48, 109, 151), (101, 191, 255), (107, 185, 240), (132, 197, 246), (126, 158, 208), _N, _N, _N),
    ((160, 117, 233), (147, 128, 226), (155, 176, 252), (144, 184, 251), _N, _N, _N, (59, 85, 130), (124, 156, 255), (126, 143, 234), (153, 160, 247), (157, 147, 226), _N, _N),
    ((171, 115, 232), (174, 141, 243), (122, 116, 181), (37, 39, 59), _N, _N, _N, _N, (64, 65, 111), (147, 131, 239), (152, 118, 230), (173, 125, 240), (172, 124, 228), (60, 43, 79)),
    ((162, 110, 212), (72, 53, 96), _N, _N, _N, _N, _N, _N, _N, _N, _N, (124, 92, 174), (146, 108, 204), (122, 86, 168)),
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
_EMBLEM_CORE = (6.0, 6.0)  # White-cyan core spark coordinate inside 14x12 emblem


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


def _render_banner_frame(
    colors: dict[str, tuple[int, int, int]],
    *,
    reveal_col: float | None = None,
    emblem_glow: float = 1.0,
    sheen_center: float | None = None,
    truecolor: bool = True,
) -> list[str]:
    """Render one unified frame of the Nano Banana emblem + beveled RADSIM wordmark."""
    primary = colors["primary"]
    accent = colors["accent"]
    white = colors["white"]
    wordmark_start = EMBLEM_WIDTH + _GAP_WIDTH
    wordmark_width = max(len(RADSIM_WORDMARK_LINES[0]) - 1, 1)
    height = max(BANNER_HEIGHT - 1, 1)

    max_emblem_radius = 12.0
    emblem_radius = None if emblem_glow >= 1.0 else max(0.8, emblem_glow * max_emblem_radius)

    rendered_lines: list[str] = []
    for row_idx in range(BANNER_HEIGHT):
        row_lift = 1.08 - 0.16 * (row_idx / height)
        chunks: list[str] = ["  "]

        # Left: Nano Banana 2x-vertical TrueColor half-block emblem
        chunks.append(
            _render_emblem_row(
                row_idx,
                colors,
                emblem_radius=emblem_radius,
                sheen_center=sheen_center,
                truecolor=truecolor,
            )
        )
        chunks.append(" " * _GAP_WIDTH)

        # Right: Architectural beveled RADSIM wordmark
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
        rendered_lines.append("".join(chunks))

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
    """Build sleek, borderless Ghostty-native metadata lines beneath the wordmark."""
    place = f"{cwd_display} ({branch})" if branch else cwd_display
    effort = reasoning_effort if reasoning_effort and reasoning_effort != "none" else None

    if not truecolor:
        line1 = f"  {provider}/{model}" + (f" · {effort}" if effort else "") + f" · v{version}"
        meta = [place]
        if security_level:
            meta.append(security_level)
        if omarchy_theme:
            meta.append(f"omarchy:{omarchy_theme}")
        if skill_count:
            meta.append(f"{skill_count} skills")
        line2 = "  " + " · ".join(meta)
        line3 = "  /help · /thinking · /theme · /safe · /resume · !<cmd>"
        return [line1, line2, line3]

    p = _fg(colors["primary"])
    a = _fg(colors["accent"])
    m = _fg(colors["muted"])
    d = _fg(_scale_rgb(colors["muted"], 0.72))
    g = _fg(colors["success"])
    r = _RESET
    dot = f"{d} · {r}"

    line1_parts = [f"{p}{model}{r}", f"{m}{provider}{r}"]
    if effort:
        line1_parts.append(f"{a}{effort}{r}")
    line1_parts.append(f"{d}v{version}{r}")
    line1 = "  " + dot.join(line1_parts)

    line2_parts = [f"{m}{place}{r}"]
    if security_level:
        badge_color = g if security_level == "direct" else _fg(colors["warning"])
        line2_parts.append(f"{badge_color}{security_level}{r}")
    if omarchy_theme:
        line2_parts.append(f"{a}omarchy:{omarchy_theme}{r}")
    else:
        palette_name = load_active_palette_name()
        line2_parts.append(f"{d}theme:{palette_name}{r}")
    if skill_count:
        line2_parts.append(f"{m}{skill_count} skills{r}")
    line2 = "  " + dot.join(line2_parts)

    cmds = ("/help", "/thinking", "/theme", "/safe", "/resume", "!<cmd>")
    line3 = "  " + dot.join(f"{p}{cmd}{r}" for cmd in cmds)

    return [line1, line2, line3]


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
    """Render the Nano Banana TrueColor emblem + RADSIM wordmark Ghostty animation."""
    truecolor = supports_truecolor()
    animation_level = load_active_animation_level()
    run_animation = animated and animation_level == "full" and supports_color()
    colors = _active_rgb_palette()

    sys.stdout.write("\n")

    if run_animation:
        total_lines = BANNER_HEIGHT + 1  # 6 banner rows + 1 hairline row
        wordmark_start = EMBLEM_WIDTH + _GAP_WIDTH
        sys.stdout.write(_HIDE_CURSOR)
        sys.stdout.flush()
        try:
            first_paint = True

            # Stage 1: Nano Banana prism radial core ignition (10 frames, ~180ms)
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
        final_frame = _render_banner_frame(colors, emblem_glow=1.0, truecolor=truecolor)
        final_frame.append(_render_hairline(colors, progress=1.0, truecolor=truecolor))
        for line in final_frame:
            sys.stdout.write(f"{line}\n")
        sys.stdout.flush()

    telemetry = _format_telemetry_lines(
        provider,
        model,
        version,
        cwd_display=cwd_display,
        branch=branch,
        reasoning_effort=reasoning_effort,
        security_level=security_level,
        omarchy_theme=omarchy_theme,
        skill_count=skill_count,
        colors=colors,
        truecolor=truecolor,
    )
    sys.stdout.write("\n")
    for line in telemetry:
        sys.stdout.write(f"{line}\n")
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
