"""A small Wayland client written from scratch (no libwayland, no pip).

Wayland is a simple binary protocol on a Unix socket. Every message is:
object id (u32), then size << 16 | opcode (u32), then the arguments,
each padded to 4 bytes. File descriptors travel beside the bytes
(SCM_RIGHTS). This module speaks just enough of it for computer use:
the registry, shared memory buffers, outputs, and the three wlroots
protocols that Hyprland and Sway both offer:

- zwlr_screencopy_manager_v1: copy the screen into our shared memory
- zwlr_virtual_pointer_manager_v1: move, click and scroll
- zwp_virtual_keyboard_manager_v1: type with a keymap we write ourselves

No root, no /dev/uinput, no helper programs.
"""

import array
import os
import select
import socket
import struct
import time


class WaylandError(RuntimeError):
    """The compositor refused something or went away."""


# Event signatures we read: (interface, opcode) -> (name, arg types).
# u uint, i int, f fixed, s string, o object, n new_id, a array, h fd.
EVENTS = {
    ("wl_display", 0): ("error", "ous"),
    ("wl_display", 1): ("delete_id", "u"),
    ("wl_registry", 0): ("global", "usu"),
    ("wl_registry", 1): ("global_remove", "u"),
    ("wl_callback", 0): ("done", "u"),
    ("wl_shm", 0): ("format", "u"),
    ("wl_buffer", 0): ("release", ""),
    ("wl_output", 0): ("geometry", "iiiiissi"),
    ("wl_output", 1): ("mode", "uiii"),
    ("wl_output", 2): ("done", ""),
    ("wl_output", 3): ("scale", "i"),
    ("wl_output", 4): ("name", "s"),
    ("wl_output", 5): ("description", "s"),
    ("wl_seat", 0): ("capabilities", "u"),
    ("wl_seat", 1): ("name", "s"),
    ("zwlr_screencopy_frame_v1", 0): ("buffer", "uuuu"),
    ("zwlr_screencopy_frame_v1", 1): ("flags", "u"),
    ("zwlr_screencopy_frame_v1", 2): ("ready", "uuu"),
    ("zwlr_screencopy_frame_v1", 3): ("failed", ""),
    ("zwlr_screencopy_frame_v1", 4): ("damage", "uuuu"),
    ("zwlr_screencopy_frame_v1", 5): ("linux_dmabuf", "uuu"),
    ("zwlr_screencopy_frame_v1", 6): ("buffer_done", ""),
    ("wl_surface", 0): ("enter", "o"),
    ("wl_surface", 1): ("leave", "o"),
    ("zwlr_layer_surface_v1", 0): ("configure", "uuu"),
    ("zwlr_layer_surface_v1", 1): ("closed", ""),
}

# Requests we send: interface -> name -> opcode.
REQUESTS = {
    "wl_display": {"sync": 0, "get_registry": 1},
    "wl_registry": {"bind": 0},
    "wl_shm": {"create_pool": 0},
    "wl_shm_pool": {"create_buffer": 0, "destroy": 1},
    "wl_buffer": {"destroy": 0},
    "zwlr_screencopy_manager_v1": {"capture_output": 0, "capture_output_region": 1},
    "zwlr_screencopy_frame_v1": {"copy": 0, "destroy": 1, "copy_with_damage": 2},
    "zwlr_virtual_pointer_manager_v1": {"create_virtual_pointer": 0, "create_virtual_pointer_with_output": 2},
    "zwlr_virtual_pointer_v1": {
        "motion": 0, "motion_absolute": 1, "button": 2, "axis": 3, "frame": 4,
        "axis_source": 5, "axis_stop": 6, "axis_discrete": 7, "destroy": 8,
    },
    "zwp_virtual_keyboard_manager_v1": {"create_virtual_keyboard": 0},
    "zwp_virtual_keyboard_v1": {"keymap": 0, "key": 1, "modifiers": 2, "destroy": 3},
    # For the notes layer (overlay.py).
    "wl_compositor": {"create_surface": 0, "create_region": 1},
    "wl_surface": {
        "destroy": 0, "attach": 1, "damage": 2, "frame": 3, "set_opaque_region": 4,
        "set_input_region": 5, "commit": 6, "set_buffer_scale": 8, "damage_buffer": 9,
    },
    "wl_region": {"destroy": 0, "add": 1},
    "zwlr_layer_shell_v1": {"get_layer_surface": 0},
    "zwlr_layer_surface_v1": {
        "set_size": 0, "set_anchor": 1, "set_exclusive_zone": 2, "set_margin": 3,
        "set_keyboard_interactivity": 4, "ack_configure": 6, "destroy": 7,
    },
}


def _pad(length):
    return (length + 3) & ~3


def encode_args(signature, args):
    """Pack request arguments. Returns (bytes, fds)."""
    out = bytearray()
    fds = []
    for kind, value in zip(signature, args):
        if kind in "uon":
            out += struct.pack("=I", value or 0)
        elif kind == "i":
            out += struct.pack("=i", value)
        elif kind == "f":
            out += struct.pack("=i", int(round(value * 256)))
        elif kind == "s":
            data = value.encode() + b"\0"
            out += struct.pack("=I", len(data)) + data + b"\0" * (_pad(len(data)) - len(data))
        elif kind == "a":
            out += struct.pack("=I", len(value)) + value + b"\0" * (_pad(len(value)) - len(value))
        elif kind == "h":
            fds.append(value)
        else:
            raise ValueError(kind)
    return bytes(out), fds


def decode_args(signature, body):
    values = []
    offset = 0
    for kind in signature:
        if kind in "uon":
            values.append(struct.unpack_from("=I", body, offset)[0])
            offset += 4
        elif kind == "i":
            values.append(struct.unpack_from("=i", body, offset)[0])
            offset += 4
        elif kind == "f":
            values.append(struct.unpack_from("=i", body, offset)[0] / 256)
            offset += 4
        elif kind in "sa":
            length = struct.unpack_from("=I", body, offset)[0]
            offset += 4
            data = body[offset : offset + length]
            values.append(data[:-1].decode(errors="replace") if kind == "s" and length else data)
            offset += _pad(length)
        elif kind == "h":
            values.append(None)
    return values


def socket_path():
    name = os.environ.get("RADSIM_COMPUTER_WAYLAND_DISPLAY") or os.environ.get("WAYLAND_DISPLAY") or "wayland-0"
    if name.startswith("/"):
        return name
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if not runtime:
        raise WaylandError("XDG_RUNTIME_DIR is not set, so the Wayland socket cannot be found")
    return os.path.join(runtime, name)


class Connection:
    """One Wayland connection with object ids and an event queue."""

    def __init__(self, path=None):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            self.sock.connect(path or socket_path())
        except OSError as error:
            raise WaylandError(f"Cannot connect to the Wayland compositor: {error}") from error
        self._next_id = 2
        self.interfaces = {1: "wl_display"}
        self.handlers = {}
        self._buffer = b""
        self.globals = {}  # interface -> list of (name, version)

        self.registry = self.new("wl_registry")
        self.handlers[self.registry] = self._on_registry
        self.send(1, "wl_display", "get_registry", "n", self.registry)
        self.roundtrip()

    # -- ids and sending ------------------------------------------------------

    def new(self, interface):
        object_id = self._next_id
        self._next_id += 1
        self.interfaces[object_id] = interface
        return object_id

    def send(self, object_id, interface, request, signature="", *args):
        opcode = REQUESTS[interface][request]
        body, fds = encode_args(signature, args)
        header = struct.pack("=II", object_id, ((8 + len(body)) << 16) | opcode)
        if fds:
            self.sock.sendmsg([header + body], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", fds))])
        else:
            self.sock.sendall(header + body)

    def bind(self, interface, version, name=None):
        entries = self.globals.get(interface)
        if not entries:
            raise WaylandError(f"The compositor does not offer {interface}")
        global_name, offered = entries[0] if name is None else next(e for e in entries if e[0] == name)
        version = min(version, offered)
        object_id = self.new(interface)
        self.send(self.registry, "wl_registry", "bind", "usun", global_name, interface, version, object_id)
        return object_id, version

    # -- reading ----------------------------------------------------------------

    def _on_registry(self, event, args):
        if event == "global":
            name, interface, version = args
            self.globals.setdefault(interface, []).append((name, version))

    def dispatch(self, timeout=None):
        """Read and handle whatever events arrive within timeout seconds."""
        if not self._buffer or len(self._buffer) < 8:
            ready, _, _ = select.select([self.sock], [], [], timeout)
            if not ready:
                return False
            data = self.sock.recv(1 << 20)
            if not data:
                raise WaylandError("The compositor closed the connection")
            self._buffer += data
        while len(self._buffer) >= 8:
            object_id, word = struct.unpack_from("=II", self._buffer, 0)
            size, opcode = word >> 16, word & 0xFFFF
            if len(self._buffer) < size:
                more = self.sock.recv(1 << 20)
                if not more:
                    raise WaylandError("The compositor closed the connection")
                self._buffer += more
                continue
            body = self._buffer[8:size]
            self._buffer = self._buffer[size:]
            interface = self.interfaces.get(object_id)
            spec = EVENTS.get((interface, opcode))
            if spec is None:
                continue
            event, signature = spec
            args = decode_args(signature, body)
            if interface == "wl_display" and event == "error":
                failing = self.interfaces.get(args[0], "object")
                raise WaylandError(f"Wayland protocol error on {failing} (code {args[1]}): {args[2]}")
            handler = self.handlers.get(object_id)
            if handler:
                handler(event, args)
        return True

    def roundtrip(self, timeout=5.0):
        done = []
        callback = self.new("wl_callback")
        self.handlers[callback] = lambda event, args: done.append(True)
        self.send(1, "wl_display", "sync", "n", callback)
        deadline = time.monotonic() + timeout
        while not done:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise WaylandError("The compositor did not answer in time")
            self.dispatch(remaining)
        self.handlers.pop(callback, None)

    def wait_for(self, condition, timeout):
        deadline = time.monotonic() + timeout
        while not condition():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            self.dispatch(remaining)
        return True

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass
