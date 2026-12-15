"""Pick the right screen backend for this machine."""

import os
import platform
import shutil


class NoBackend(RuntimeError):
    """No way to see or control the screen here."""


def detect_backend_name():
    forced = os.environ.get("RADSIM_COMPUTER_BACKEND")
    if forced:
        return forced
    system = platform.system()
    if system == "Darwin":
        return "macos"
    if system == "Linux":
        if os.environ.get("RADSIM_COMPUTER_DISPLAY"):
            return "x11"
        if os.environ.get("WAYLAND_DISPLAY") and shutil.which("grim"):
            return "wayland"
        if os.environ.get("DISPLAY"):
            return "x11"
        if os.environ.get("WAYLAND_DISPLAY"):
            return "wayland"
    raise NoBackend(f"Computer use is not supported here ({system}, no display found)")


def open_backend(name=None):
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
    if name == "wayland":
        from .wayland import WaylandBackend

        return WaylandBackend()
    raise NoBackend(f"Unknown computer backend {name!r}")
