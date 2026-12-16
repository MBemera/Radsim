"""Open an app by its name, the way a person would from the app launcher.

Skydive opens whatever app the task needs (CapCut, a game, Excalidraw in
Chrome) without setup. RadSim does the same from the desktop's own list
of apps: the .desktop files on Linux, /Applications on a Mac. Only
installed apps can be opened, by name. No shell runs, and no path or
command from the model is ever executed.
"""

import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path


class AppError(RuntimeError):
    """No app, or more than one, matches the name."""


def _app_dirs():
    data_home = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local/share")
    data_dirs = (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")
    dirs = [Path(data_home) / "applications"] + [Path(d) / "applications" for d in data_dirs if d]
    dirs += [Path("/var/lib/flatpak/exports/share/applications"), Path.home() / ".local/share/flatpak/exports/share/applications"]
    return dirs


def read_desktop_file(path):
    """The [Desktop Entry] keys of one .desktop file."""
    entry = {}
    in_main = False
    try:
        lines = Path(path).read_text(errors="replace").splitlines()
    except OSError:
        return entry
    for line in lines:
        line = line.strip()
        if line.startswith("["):
            in_main = line == "[Desktop Entry]"
            continue
        if in_main and "=" in line and not line.startswith("#"):
            key, _, value = line.partition("=")
            entry.setdefault(key.strip(), value.strip())
    return entry


def list_apps(dirs=None):
    """Installed apps a person could open: {desktop id: entry}."""
    apps = {}
    for directory in dirs or _app_dirs():
        if not directory.is_dir():
            continue
        for path in sorted(directory.rglob("*.desktop")):
            desktop_id = str(path.relative_to(directory)).replace("/", "-")
            if desktop_id in apps:
                continue  # the first directory wins, as in the XDG spec
            entry = read_desktop_file(path)
            if entry.get("Type", "Application") != "Application" or entry.get("NoDisplay") == "true" or entry.get("Hidden") == "true":
                continue
            if not entry.get("Name") or not entry.get("Exec"):
                continue
            entry["_path"] = str(path)
            apps[desktop_id] = entry
    return apps


def find_app(name, apps):
    """Match a spoken name to one app: exact name, then words, then part."""
    wanted = " ".join(name.lower().split())
    exact = [key for key, entry in apps.items() if entry["Name"].lower() == wanted or key.lower() == f"{wanted}.desktop"]
    if len(exact) == 1:
        return exact[0]
    if exact:
        raise AppError(f"More than one app is called {name!r}: {', '.join(apps[k]['Name'] for k in exact)}")
    starts = [key for key, entry in apps.items() if entry["Name"].lower().startswith(wanted)]
    if len(starts) == 1:
        return starts[0]
    contains = starts or [
        key for key, entry in apps.items()
        if wanted in entry["Name"].lower() or wanted in entry.get("GenericName", "").lower() or wanted in entry.get("Keywords", "").lower()
    ]
    if len(contains) == 1:
        return contains[0]
    if contains:
        names = sorted({apps[key]["Name"] for key in contains})[:8]
        raise AppError(f"{name!r} matches several apps: {', '.join(names)}. Say which one.")
    raise AppError(f"No installed app is called {name!r}")


def exec_argv(entry):
    """The command a .desktop Exec line runs, with field codes removed."""
    argv = []
    for part in shlex.split(entry["Exec"]):
        if part in ("%f", "%F", "%u", "%U", "%d", "%D", "%n", "%N", "%v", "%m"):
            continue
        if part == "%i":
            if entry.get("Icon"):
                argv += ["--icon", entry["Icon"]]
            continue
        argv.append(part.replace("%c", entry.get("Name", "")).replace("%k", entry.get("_path", "")).replace("%%", "%"))
    return argv


def open_app(name, platform=None, dirs=None, runner=subprocess.Popen):
    """Start an installed app by its name. Returns the name that was opened."""
    platform = platform or sys.platform
    if platform == "darwin":
        result = subprocess.run(["open", "-a", name], capture_output=True, text=True, timeout=10)
        if result.returncode != 0:
            raise AppError(f"No app called {name!r} could be opened: {result.stderr.strip()[:200]}")
        return name
    apps = list_apps(dirs)
    desktop_id = find_app(name, apps)
    entry = apps[desktop_id]
    launcher = shutil.which("gtk-launch") if dirs is None else None
    argv = [launcher, desktop_id.removesuffix(".desktop")] if launcher else exec_argv(entry)
    runner(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    return entry["Name"]
