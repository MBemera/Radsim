"""Pick the right screen backend for this machine, at runtime.

Order on Linux (Linux comes first; see docs/computer-use-research.md):

1. Wayland with the wlroots protocols (Hyprland/Omarchy, Sway, river,
   Wayfire, labwc, niri...): the native backend. RadSim talks to the
   compositor itself; fastest path, no dialogs.
2. Wayland without them (GNOME, KDE, COSMIC...): the desktop portal
   (RemoteDesktop + ScreenCast). One permission dialog on first use.
3. X11 (Xorg sessions, Xvfb): XShm capture and XTest input.

On a Wayland desktop RadSim never drops to X11 by itself: through
Xwayland it would see and control X11 apps only, which looks like it
works and then misses most windows. RADSIM_COMPUTER_BACKEND=x11 asks for
that on purpose.

macOS uses Quartz (secondary path). Windows has a reserved slot.
"""

import os
import platform


class NoBackend(RuntimeError):
    """No way to see or control the screen here."""


BACKENDS = ("wayland", "portal", "x11", "macos", "windows")


def detect_backend_name():
    """The first backend to try. open_backend() may move on to the next."""
    forced = os.environ.get("RADSIM_COMPUTER_BACKEND")
    if forced:
        return forced
    system = platform.system()
    if system == "Darwin":
        return "macos"
    if system == "Windows":
        return "windows"
    if system == "Linux":
        if os.environ.get("RADSIM_COMPUTER_DISPLAY"):
            return "x11"
        if os.environ.get("WAYLAND_DISPLAY") or os.environ.get("RADSIM_COMPUTER_WAYLAND_DISPLAY"):
            return "wayland"
        if os.environ.get("DISPLAY"):
            return "x11"
    raise NoBackend(f"Computer use is not supported here ({system}, no display found)")


def open_backend(name=None):
    forced = bool(name or os.environ.get("RADSIM_COMPUTER_BACKEND"))
    name = name or detect_backend_name()
    if name == "x11":
        from .x11 import X11Backend, X11Unavailable

        try:
            return X11Backend()
        except X11Unavailable as error:
            raise NoBackend(str(error)) from error
    if name == "macos":
        from .macos import MacBackend

        return MacBackend()
    if name == "windows":
        from .windows import WindowsBackend

        return WindowsBackend()
    if name == "portal":
        return _open_portal()
    if name == "wayland":
        from .wayland import WaylandBackend
        from .wire import WaylandError

        try:
            return WaylandBackend(os.environ.get("RADSIM_COMPUTER_OUTPUT"))
        except (WaylandError, OSError) as error:
            if forced:
                raise NoBackend(str(error)) from error
            native_problem = str(error)
        try:
            return _open_portal()
        except NoBackend as error:
            hint = ""
            if os.environ.get("DISPLAY"):
                hint = (" Xwayland is running, so RADSIM_COMPUTER_BACKEND=x11 would work, but only for X11 apps"
                        " (most native Wayland windows would be invisible to RadSim).")
            raise NoBackend(f"{native_problem.rstrip('.')}. The desktop portal did not work either ({error}).{hint}") from error
    raise NoBackend(f"Unknown computer backend {name!r} (choose from {', '.join(BACKENDS)})")


def _open_portal():
    from .dbus_min import DBusError
    from .portal import PortalBackend, PortalError

    try:
        return PortalBackend()
    except (PortalError, DBusError, OSError) as error:
        raise NoBackend(f"desktop portal: {error}") from error
