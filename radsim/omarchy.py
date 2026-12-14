"""Omarchy Linux detection, live theme loading, shared skills, and desktop helpers.

When RadSim runs on Omarchy (Arch Linux + Hyprland + Omarchy shell), this
module integrates with:
- The active Omarchy desktop theme (~/.local/state/omarchy/current/theme/colors.toml)
- Shared personal agent instructions (~/.agents/AGENTS.md)
- Shared Agent Skills (~/.agents/skills/*/SKILL.md)
- Wayland/Omarchy desktop utilities (wl-copy, omarchy-notification-send, systemd-inhibit)

On non-Omarchy systems every helper degrades cleanly with zero extra dependencies.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

try:
    import tomllib
except ImportError:  # Python 3.10 fallback
    tomllib = None

logger = logging.getLogger(__name__)

# Blank header written by `omarchy agent instructions` before the user adds rules.
_OMARCHY_BLANK_AGENTS_HEADER = (
    "<!-- Your instructions for every coding agent. Omarchy links this file into each "
    "agent harness (Claude Code, Codex, Pi, OpenCode, and the rest), so what you write "
    "here applies to all of them. -->"
)

_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


@dataclass(frozen=True)
class DiscoveredSkill:
    """Metadata for a SKILL.md discovered from shared or project skill directories."""

    name: str
    description: str
    path: Path
    source: str  # "shared", "radsim", "project", "cli"


def _xdg_state_home() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")


def _xdg_config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def is_omarchy() -> bool:
    """Return True when running on an Omarchy desktop installation."""
    if sys.platform != "linux":
        return False
    if os.environ.get("OMARCHY_PATH"):
        return True
    candidates = (
        Path("/usr/share/omarchy"),
        _xdg_state_home() / "omarchy",
        _xdg_config_home() / "omarchy",
    )
    return any(path.exists() for path in candidates)


def omarchy_theme_dir() -> Path | None:
    """Locate the active Omarchy theme directory if present."""
    candidates = (
        _xdg_state_home() / "omarchy" / "current" / "theme",
        Path.home() / ".local" / "state" / "omarchy" / "current" / "theme",
        _xdg_config_home() / "omarchy" / "current" / "theme",
    )
    for candidate in candidates:
        if (candidate / "colors.toml").is_file():
            return candidate
    return None


def omarchy_theme_name() -> str | None:
    """Return the active Omarchy theme name (e.g. 'golden-mountains'), or None."""
    candidates = (
        _xdg_state_home() / "omarchy" / "current" / "theme.name",
        Path.home() / ".local" / "state" / "omarchy" / "current" / "theme.name",
        _xdg_config_home() / "omarchy" / "current" / "theme.name",
    )
    for candidate in candidates:
        if candidate.is_file():
            try:
                name = candidate.read_text(encoding="utf-8").strip()
                if name:
                    return name
            except OSError:
                continue
    return None


def _parse_simple_toml(text: str) -> dict[str, str]:
    """Minimal key = "value" parser fallback for Python 3.10 without tomllib."""
    if tomllib is not None:
        try:
            data = tomllib.loads(text)
            return {k: str(v) for k, v in data.items() if isinstance(v, str)}
        except Exception:
            pass

    parsed: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        if key:
            parsed[key] = value
    return parsed


def _valid_hex(value: str | None, fallback: str) -> str:
    if isinstance(value, str) and _HEX_COLOR_RE.match(value.strip()):
        return value.strip()
    return fallback


def load_omarchy_colors() -> dict[str, str] | None:
    """Load the active Omarchy theme colors mapped to RadSim's palette keys.

    Returns None if no Omarchy colors.toml is present.
    """
    theme_dir = omarchy_theme_dir()
    if theme_dir is None:
        return None

    colors_file = theme_dir / "colors.toml"
    try:
        raw = _parse_simple_toml(colors_file.read_text(encoding="utf-8"))
    except OSError:
        logger.debug("Failed to read Omarchy colors.toml at %s", colors_file, exc_info=True)
        return None

    if not raw:
        return None

    return {
        "primary": _valid_hex(raw.get("accent") or raw.get("cyan") or raw.get("blue"), "#4CC2FF"),
        "accent": _valid_hex(raw.get("magenta") or raw.get("bright_magenta") or raw.get("accent"), "#B884E6"),
        "success": _valid_hex(raw.get("green") or raw.get("bright_green"), "#6DB876"),
        "warning": _valid_hex(raw.get("yellow") or raw.get("orange"), "#E6AA42"),
        "error": _valid_hex(raw.get("red") or raw.get("bright_red"), "#E85D68"),
        "muted": _valid_hex(raw.get("dark_foreground") or raw.get("muted"), "#8B92A0"),
        "subtle": _valid_hex(raw.get("lighter_background") or raw.get("background"), "#24272F"),
        "foreground": _valid_hex(raw.get("foreground"), "#E4E6EB"),
        "background": _valid_hex(raw.get("background"), "#181A1F"),
    }


def read_global_agents_md() -> str:
    """Read ~/.agents/AGENTS.md (shared across Omarchy coding agents).

    Returns an empty string when absent or containing only Omarchy's default
    placeholder HTML comment.
    """
    candidates = (
        Path.home() / ".agents" / "AGENTS.md",
        _xdg_config_home() / "AGENTS.md",
    )
    for candidate in candidates:
        if not candidate.is_file():
            continue
        try:
            text = candidate.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if not text or text == _OMARCHY_BLANK_AGENTS_HEADER:
            continue
        # Strip HTML-only comments if nothing else remains.
        without_comments = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL).strip()
        if not without_comments:
            continue
        return text
    return ""


def read_project_context_files(project_dir: Path | None = None) -> list[tuple[Path, str]]:
    """Discover project instruction files (AGENTS.md, CLAUDE.md, RADSIM.md, .radsim/agents.md).

    Returns a deduplicated list of (path, content) pairs.
    """
    root = (project_dir or Path.cwd()).resolve()
    candidates = [
        root / "AGENTS.md",
        root / "CLAUDE.md",
        root / "RADSIM.md",
        root / ".radsim" / "agents.md",
    ]

    results: list[tuple[Path, str]] = []
    seen_real: set[Path] = set()
    for candidate in candidates:
        if not candidate.is_file():
            continue
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if resolved in seen_real:
            continue
        seen_real.add(resolved)
        try:
            content = candidate.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if content:
            results.append((candidate, content))
    return results


def _parse_skill_frontmatter(skill_file: Path) -> tuple[str, str]:
    """Extract (name, description) from YAML frontmatter of a SKILL.md file."""
    try:
        text = skill_file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return skill_file.parent.name, ""

    name = skill_file.parent.name
    description = ""

    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) >= 3:
            fm = parts[1]
            lines = fm.splitlines()
            idx = 0
            while idx < len(lines):
                line = lines[idx]
                stripped = line.strip()
                if stripped.startswith("name:"):
                    val = stripped[5:].strip().strip('"').strip("'")
                    if val:
                        name = val
                elif stripped.startswith("description:"):
                    val = stripped[12:].strip()
                    if val in (">", "|", ">-", "|-"):
                        block_lines = []
                        idx += 1
                        while idx < len(lines) and (lines[idx].startswith(" ") or lines[idx].startswith("\t") or not lines[idx].strip()):
                            if lines[idx].strip():
                                block_lines.append(lines[idx].strip())
                            idx += 1
                        description = " ".join(block_lines)
                        continue
                    description = val.strip('"').strip("'")
                idx += 1

    if not description:
        # Fallback: first non-heading non-empty line in body.
        body = text.split("---", 2)[-1] if text.startswith("---") else text
        for line in body.splitlines():
            stripped = line.strip()
            if stripped and not stripped.startswith("#"):
                description = stripped[:200]
                break

    return name, description


def _scan_skill_dir(directory: Path, source: str) -> list[DiscoveredSkill]:
    """Scan a directory for */SKILL.md or direct SKILL.md files."""
    if not directory.exists():
        return []

    found: list[DiscoveredSkill] = []
    if directory.is_file() and directory.name.upper() == "SKILL.MD":
        name, desc = _parse_skill_frontmatter(directory)
        return [DiscoveredSkill(name=name, description=desc, path=directory.resolve(), source=source)]

    if not directory.is_dir():
        return []

    direct = directory / "SKILL.md"
    if direct.is_file():
        name, desc = _parse_skill_frontmatter(direct)
        return [DiscoveredSkill(name=name, description=desc, path=direct.resolve(), source=source)]

    try:
        entries = sorted(directory.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return []

    for entry in entries:
        skill_md = entry / "SKILL.md"
        if skill_md.is_file():
            name, desc = _parse_skill_frontmatter(skill_md)
            found.append(DiscoveredSkill(name=name, description=desc, path=skill_md.resolve(), source=source))
    return found


def discover_agent_skills(
    *,
    project_dir: Path | None = None,
    extra_paths: list[str | Path] | None = None,
) -> list[DiscoveredSkill]:
    """Discover SKILL.md files across Omarchy/shared, RadSim, project, and CLI dirs.

    Project skills and explicit CLI skills override shared skills of the same name.
    """
    cwd = (project_dir or Path.cwd()).resolve()
    search_roots: list[tuple[Path, str]] = [
        (Path.home() / ".agents" / "skills", "shared"),
        (Path.home() / ".radsim" / "skills", "radsim"),
        (cwd / ".agents" / "skills", "project"),
        (cwd / ".radsim" / "skills", "project"),
    ]
    for extra in extra_paths or []:
        search_roots.append((Path(extra).expanduser(), "cli"))

    by_name: dict[str, DiscoveredSkill] = {}
    for root, source in search_roots:
        for skill in _scan_skill_dir(root, source):
            by_name[skill.name] = skill

    return sorted(by_name.values(), key=lambda s: s.name.lower())


def format_discovered_skills_for_prompt(skills: list[DiscoveredSkill]) -> str:
    """Render discovered SKILL.md index for the system prompt (progressive disclosure)."""
    if not skills:
        return ""

    lines = [
        "\n\n## Available Skills",
        "When a skill matches the user's request, read its SKILL.md with `read_file` before acting:",
        "",
    ]
    for skill in skills:
        desc = skill.description
        if len(desc) > 280:
            desc = desc[:277].rstrip() + "..."
        lines.append(f"- **{skill.name}** (`{skill.path}`): {desc}")
    return "\n".join(lines)


def get_omarchy_environment_prompt() -> str:
    """Return a concise Omarchy environment note when running on Omarchy."""
    if not is_omarchy():
        return ""

    theme = omarchy_theme_name() or "system"
    return (
        "\n\n## Environment (Omarchy Linux)\n"
        f"- Running on Omarchy (Arch Linux + Hyprland/Wayland, active theme: `{theme}`).\n"
        "- The `omarchy` CLI is available on PATH (`omarchy commands` lists groups). "
        "For desktop customization, read the `omarchy` skill in `~/.agents/skills/omarchy/SKILL.md` first.\n"
        "- Never modify files inside `/usr/share/omarchy/` (read-only package tree); edit `~/.config/` instead."
    )


def copy_to_clipboard(text: str) -> bool:
    """Copy text to the system clipboard (Wayland wl-copy, X11, or macOS pbcopy)."""
    commands = []
    if shutil.which("wl-copy"):
        commands.append(["wl-copy"])
    if shutil.which("xclip"):
        commands.append(["xclip", "-selection", "clipboard"])
    if shutil.which("xsel"):
        commands.append(["xsel", "--clipboard", "--input"])
    if shutil.which("pbcopy"):
        commands.append(["pbcopy"])

    for cmd in commands:
        try:
            subprocess.run(cmd, input=text, text=True, check=True, timeout=5)
            return True
        except Exception:
            continue
    return False


def send_desktop_notification(title: str, body: str = "") -> bool:
    """Send a desktop notification via Omarchy or libnotify if available."""
    if shutil.which("omarchy-notification-send"):
        cmd = ["omarchy-notification-send", title, body]
    elif shutil.which("notify-send"):
        cmd = ["notify-send", title, body]
    else:
        return False

    try:
        subprocess.run(cmd, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
        return True
    except Exception:
        return False


def install_omarchy_launcher() -> Path:
    """Create a ~/.local/share/applications/radsim.desktop launcher for Omarchy/Linux."""
    apps_dir = Path.home() / ".local" / "share" / "applications"
    apps_dir.mkdir(parents=True, exist_ok=True)
    desktop_file = apps_dir / "radsim.desktop"

    if shutil.which("omarchy-launch-tui"):
        exec_line = "omarchy-launch-tui --app-id=org.omarchy.agent radsim"
        terminal = "false"
    else:
        exec_line = "radsim"
        terminal = "true"

    content = (
        "[Desktop Entry]\n"
        "Version=1.0\n"
        "Name=RadSim\n"
        "Comment=Radically Simple Coding Agent\n"
        f"Exec={exec_line}\n"
        f"Terminal={terminal}\n"
        "Type=Application\n"
        "Icon=utilities-terminal\n"
        "Categories=Development;Utility;\n"
        "StartupNotify=false\n"
    )
    desktop_file.write_text(content, encoding="utf-8")

    if shutil.which("update-desktop-database"):
        subprocess.run(
            ["update-desktop-database", str(apps_dir)],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    return desktop_file
