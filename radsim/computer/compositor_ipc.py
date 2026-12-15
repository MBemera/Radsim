"""Ask the compositor about windows and the pointer (Hyprland or Sway).

Wayland clients cannot see other windows or the global pointer, but
Hyprland and Sway answer on their own IPC sockets:

- Hyprland: $XDG_RUNTIME_DIR/hypr/$HYPRLAND_INSTANCE_SIGNATURE/.socket.sock
  (older versions: /tmp/hypr/...). Send "j/activewindow", get JSON back.
- Sway: $SWAYSOCK, the i3 IPC format ("i3-ipc" + length + type + JSON).
"""

import json
import os
import socket
import struct


def hyprland_socket():
    signature = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
    if not signature:
        return None
    candidates = []
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime:
        candidates.append(os.path.join(runtime, "hypr", signature, ".socket.sock"))
    candidates.append(os.path.join("/tmp/hypr", signature, ".socket.sock"))
    return next((path for path in candidates if os.path.exists(path)), None)


def hyprland_request(command, path=None, timeout=0.5):
    path = path or hyprland_socket()
    if not path:
        return None
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        sock.connect(path)
        sock.sendall(command.encode())
        chunks = []
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)
    text = b"".join(chunks).decode(errors="replace")
    return json.loads(text) if command.startswith("j/") and text.strip().startswith(("{", "[")) else text


def sway_request(message_type, payload="", path=None, timeout=0.5):
    path = path or os.environ.get("SWAYSOCK")
    if not path or not os.path.exists(path):
        return None
    body = payload.encode()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        sock.connect(path)
        sock.sendall(b"i3-ipc" + struct.pack("=II", len(body), message_type) + body)
        header = b""
        while len(header) < 14:
            header += sock.recv(14 - len(header))
        length, _ = struct.unpack("=II", header[6:])
        data = b""
        while len(data) < length:
            data += sock.recv(length - len(data))
    return json.loads(data)


SWAY_GET_TREE = 4
SWAY_GET_OUTPUTS = 3


def _find_focused(node):
    if node.get("focused"):
        return node
    for child in node.get("nodes", []) + node.get("floating_nodes", []):
        found = _find_focused(child)
        if found:
            return found
    return None


class CompositorInfo:
    """Window title, pointer position and focused output, where known."""

    def __init__(self):
        self.kind = "hyprland" if hyprland_socket() else ("sway" if os.environ.get("SWAYSOCK") else None)

    def active_window(self):
        try:
            if self.kind == "hyprland":
                window = hyprland_request("j/activewindow") or {}
                return {"title": window.get("title", ""), "class": window.get("class", "")}
            if self.kind == "sway":
                node = _find_focused(sway_request(SWAY_GET_TREE) or {}) or {}
                return {"title": node.get("name") or "", "class": node.get("app_id") or (node.get("window_properties") or {}).get("class", "")}
        except (OSError, ValueError):
            pass
        return {"title": "", "class": ""}

    def cursor(self):
        """Global pointer position in layout coordinates, or None."""
        if self.kind == "hyprland":
            try:
                position = hyprland_request("j/cursorpos")
                return position["x"], position["y"]
            except (OSError, ValueError, KeyError, TypeError):
                return None
        return None

    def focused_output(self):
        try:
            if self.kind == "hyprland":
                for monitor in hyprland_request("j/monitors") or []:
                    if monitor.get("focused"):
                        return monitor.get("name")
            if self.kind == "sway":
                for output in sway_request(SWAY_GET_OUTPUTS) or []:
                    if output.get("focused"):
                        return output.get("name")
        except (OSError, ValueError):
            pass
        return None

    def output_layout(self, name):
        """(x, y, logical width, logical height) of an output, or None."""
        try:
            if self.kind == "hyprland":
                for monitor in hyprland_request("j/monitors") or []:
                    if monitor.get("name") == name:
                        scale = monitor.get("scale") or 1
                        return monitor["x"], monitor["y"], round(monitor["width"] / scale), round(monitor["height"] / scale)
            if self.kind == "sway":
                for output in sway_request(SWAY_GET_OUTPUTS) or []:
                    if output.get("name") == name:
                        rect = output["rect"]
                        return rect["x"], rect["y"], rect["width"], rect["height"]
        except (OSError, ValueError, KeyError):
            pass
        return None
