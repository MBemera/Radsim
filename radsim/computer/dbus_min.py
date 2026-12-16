"""A small D-Bus client, enough for the desktop portals.

GNOME and KDE do not let apps inject input or read the screen directly.
They offer xdg-desktop-portal instead: RemoteDesktop for input and
ScreenCast or Screenshot for the screen, each behind a one-time user
dialog. Those portals are D-Bus services. RadSim speaks D-Bus itself
(no dbus-python, no jeepney) so it keeps its no-extra-dependency rule.

Covers: the session bus over a Unix socket, EXTERNAL auth, Unix fd
passing, method calls, signals, and the basic, array, struct, dict and
variant types. Little-endian only on the sending side; both on reading.
"""

import array
import os
import select
import socket
import struct
import time

METHOD_CALL, METHOD_RETURN, ERROR, SIGNAL = 1, 2, 3, 4
_FIXED = {"y": ("B", 1), "b": ("I", 4), "n": ("h", 2), "q": ("H", 2), "i": ("i", 4), "u": ("I", 4),
          "x": ("q", 8), "t": ("Q", 8), "d": ("d", 8), "h": ("I", 4)}


class DBusError(RuntimeError):
    def __init__(self, name, message=""):
        super().__init__(f"{name}: {message}" if message else name)
        self.name = name


class Variant:
    __slots__ = ("signature", "value")

    def __init__(self, signature, value):
        self.signature = signature
        self.value = value

    def __repr__(self):
        return f"Variant({self.signature!r}, {self.value!r})"


def split_signature(signature):
    """'a{sv}u(ii)' -> ['a{sv}', 'u', '(ii)']"""
    types, index = [], 0
    while index < len(signature):
        end = _type_end(signature, index)
        types.append(signature[index:end])
        index = end
    return types


def _type_end(signature, index):
    char = signature[index]
    if char == "a":
        return _type_end(signature, index + 1)
    if char in "({":
        close = ")" if char == "(" else "}"
        depth, index = 0, index
        while True:
            if signature[index] in "({":
                depth += 1
            elif signature[index] in ")}":
                depth -= 1
                if depth == 0:
                    return index + 1
            index += 1
    return index + 1


def _alignment(type_code):
    char = type_code[0]
    if char in "({":
        return 8
    if char in "sobahiu":
        return 4
    if char in "gyv":
        return 1
    return _FIXED[char][1]


class _Writer:
    def __init__(self):
        self.data = bytearray()
        self.fds = []

    def pad(self, size):
        self.data += b"\0" * (-len(self.data) % size)

    def write(self, type_code, value):
        char = type_code[0]
        if char in _FIXED:
            fmt, size = _FIXED[char]
            self.pad(size)
            if char == "h":
                self.fds.append(value)
                value = len(self.fds) - 1
            elif char == "b":
                value = 1 if value else 0
            self.data += struct.pack("<" + fmt, value)
        elif char in "so":
            encoded = value.encode()
            self.pad(4)
            self.data += struct.pack("<I", len(encoded)) + encoded + b"\0"
        elif char == "g":
            encoded = value.encode()
            self.data += struct.pack("<B", len(encoded)) + encoded + b"\0"
        elif char == "v":
            if not isinstance(value, Variant):
                value = Variant(_guess(value), value)
            self.write("g", value.signature)
            self.write(value.signature, value.value)
        elif char == "a":
            item = type_code[1:]
            self.pad(4)
            length_at = len(self.data)
            self.data += b"\0\0\0\0"
            self.pad(_alignment(item))
            start = len(self.data)
            if item[0] == "{":
                key_type, value_type = split_signature(item[1:-1])
                for key, element in value.items():
                    self.pad(8)
                    self.write(key_type, key)
                    self.write(value_type, element)
            else:
                for element in value:
                    self.write(item, element)
            struct.pack_into("<I", self.data, length_at, len(self.data) - start)
        elif char == "(":
            self.pad(8)
            for part, element in zip(split_signature(type_code[1:-1]), value):
                self.write(part, element)
        else:
            raise ValueError(f"cannot write D-Bus type {type_code!r}")


def _guess(value):
    if isinstance(value, bool):
        return "b"
    if isinstance(value, int):
        return "u" if value >= 0 else "i"
    if isinstance(value, float):
        return "d"
    if isinstance(value, str):
        return "s"
    raise ValueError(f"wrap {value!r} in Variant(signature, value)")


class _Reader:
    def __init__(self, data, little, fds=()):
        self.data = data
        self.pos = 0
        self.prefix = "<" if little else ">"
        self.fds = fds

    def pad(self, size):
        self.pos += -self.pos % size

    def read(self, type_code):
        char = type_code[0]
        if char in _FIXED:
            fmt, size = _FIXED[char]
            self.pad(size)
            (value,) = struct.unpack_from(self.prefix + fmt, self.data, self.pos)
            self.pos += size
            if char == "b":
                return bool(value)
            if char == "h":
                return self.fds[value] if value < len(self.fds) else -1
            return value
        if char in "so":
            self.pad(4)
            (length,) = struct.unpack_from(self.prefix + "I", self.data, self.pos)
            self.pos += 4
            value = bytes(self.data[self.pos : self.pos + length]).decode()
            self.pos += length + 1
            return value
        if char == "g":
            length = self.data[self.pos]
            value = bytes(self.data[self.pos + 1 : self.pos + 1 + length]).decode()
            self.pos += length + 2
            return value
        if char == "v":
            signature = self.read("g")
            return self.read(signature)
        if char == "a":
            item = type_code[1:]
            self.pad(4)
            (length,) = struct.unpack_from(self.prefix + "I", self.data, self.pos)
            self.pos += 4
            self.pad(_alignment(item))
            end = self.pos + length
            if item[0] == "{":
                key_type, value_type = split_signature(item[1:-1])
                result = {}
                while self.pos < end:
                    self.pad(8)
                    key = self.read(key_type)
                    result[key] = self.read(value_type)
                return result
            result = []
            while self.pos < end:
                result.append(self.read(item))
            return result
        if char == "(":
            self.pad(8)
            return tuple(self.read(part) for part in split_signature(type_code[1:-1]))
        raise ValueError(f"cannot read D-Bus type {type_code!r}")


class Message:
    __slots__ = ("type", "serial", "fields", "body")

    def __init__(self, kind, serial, fields, body):
        self.type = kind
        self.serial = serial
        self.fields = fields
        self.body = body

    path = property(lambda self: self.fields.get(1))
    interface = property(lambda self: self.fields.get(2))
    member = property(lambda self: self.fields.get(3))
    reply_serial = property(lambda self: self.fields.get(5))
    sender = property(lambda self: self.fields.get(7))


def session_bus_address():
    address = os.environ.get("DBUS_SESSION_BUS_ADDRESS")
    if not address:
        runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
        return f"{runtime}/bus"
    return socket_path(address)


def socket_path(address):
    """The Unix socket in a D-Bus address like 'unix:path=/run/bus,guid=…'."""
    for part in address.split(";"):
        if part.startswith("unix:"):
            options = dict(item.split("=", 1) for item in part[5:].split(",") if "=" in item)
            if "path" in options:
                return options["path"]
            if "abstract" in options:
                return "\0" + options["abstract"]
    raise DBusError("org.freedesktop.DBus.Error.BadAddress", f"no Unix socket in {address!r}")


class Bus:
    """A connection to the session bus."""

    def __init__(self, address=None):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.connect(address or session_bus_address())
        self._buffer = bytearray()
        self._fds = []
        self._serial = 0
        self.pending = []  # signals and stray messages
        self._auth()
        (self.unique_name,) = self.call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "Hello")

    def _auth(self):
        uid = str(os.getuid()).encode().hex()
        self.sock.sendall(b"\0AUTH EXTERNAL " + uid.encode() + b"\r\n")
        if not self._line().startswith(b"OK"):
            raise DBusError("org.freedesktop.DBus.Error.AuthFailed", "the session bus refused EXTERNAL auth")
        self.sock.sendall(b"NEGOTIATE_UNIX_FD\r\n")
        self.unix_fds = self._line().startswith(b"AGREE_UNIX_FD")
        self.sock.sendall(b"BEGIN\r\n")

    def _line(self):
        while b"\r\n" not in self._buffer:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise DBusError("org.freedesktop.DBus.Error.Disconnected", "bus closed during auth")
            self._buffer += chunk
        line, _, rest = bytes(self._buffer).partition(b"\r\n")
        self._buffer = bytearray(rest)
        return line

    # -- sending -------------------------------------------------------------

    def send(self, kind, path=None, interface=None, member=None, destination=None, signature="", args=(), flags=0, reply_serial=None):
        self._serial += 1
        body = _Writer()
        for type_code, value in zip(split_signature(signature), args):
            body.write(type_code, value)
        fields = []
        if path:
            fields.append((1, Variant("o", path)))
        if interface:
            fields.append((2, Variant("s", interface)))
        if member:
            fields.append((3, Variant("s", member)))
        if reply_serial is not None:
            fields.append((5, Variant("u", reply_serial)))
        if destination:
            fields.append((6, Variant("s", destination)))
        if signature:
            fields.append((8, Variant("g", signature)))
        if body.fds:
            fields.append((9, Variant("u", len(body.fds))))
        header = _Writer()
        header.write("y", ord("l"))
        header.write("y", kind)
        header.write("y", flags)
        header.write("y", 1)
        header.write("u", len(body.data))
        header.write("u", self._serial)
        header.write("a(yv)", fields)
        header.pad(8)
        data = bytes(header.data + body.data)
        if body.fds:
            self.sock.sendmsg([data], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", body.fds))])
        else:
            self.sock.sendall(data)
        return self._serial

    def call(self, destination, path, interface, member, signature="", args=(), timeout=10.0):
        serial = self.send(METHOD_CALL, path, interface, member, destination, signature, args)
        deadline = time.monotonic() + timeout
        while True:
            message = self._receive(deadline)
            if message is None:
                raise DBusError("org.freedesktop.DBus.Error.Timeout", f"{interface}.{member} did not answer")
            if message.type in (METHOD_RETURN, ERROR) and message.reply_serial == serial:
                if message.type == ERROR:
                    text = message.body[0] if message.body and isinstance(message.body[0], str) else ""
                    raise DBusError(message.fields.get(4, "org.freedesktop.DBus.Error.Failed"), text)
                return message.body
            self.pending.append(message)

    def add_match(self, rule):
        self.call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "AddMatch", "s", (rule,))

    def wait_signal(self, test, timeout):
        """Return the first signal for which test(message) is true."""
        deadline = time.monotonic() + timeout
        while True:
            for index, message in enumerate(self.pending):
                if message.type == SIGNAL and test(message):
                    return self.pending.pop(index)
            message = self._receive(deadline)
            if message is None:
                return None
            self.pending.append(message)

    def reply(self, call, signature="", args=()):
        """Answer a method call (used by tests that play a service)."""
        return self.send(METHOD_RETURN, destination=call.sender, signature=signature, args=args, reply_serial=call.serial)

    def emit(self, path, interface, member, signature="", args=()):
        return self.send(SIGNAL, path, interface, member, signature=signature, args=args)

    def next_message(self, timeout):
        if self.pending:
            return self.pending.pop(0)
        return self._receive(time.monotonic() + timeout)

    # -- receiving -----------------------------------------------------------

    def _receive(self, deadline):
        while True:
            message = self._parse()
            if message is not None:
                return message
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([self.sock], [], [], remaining)[0]:
                return None
            data, ancillary, _, _ = self.sock.recvmsg(65536, socket.CMSG_SPACE(16 * 4))
            if not data:
                raise DBusError("org.freedesktop.DBus.Error.Disconnected", "the session bus closed the connection")
            for level, kind, payload in ancillary:
                if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                    fds = array.array("i")
                    fds.frombytes(payload[: len(payload) - len(payload) % 4])
                    self._fds += list(fds)
            self._buffer += data

    def _parse(self):
        if len(self._buffer) < 16:
            return None
        little = self._buffer[0] == ord("l")
        prefix = "<" if little else ">"
        body_length, serial, fields_length = struct.unpack_from(prefix + "III", self._buffer, 4)
        header_end = 16 + fields_length + (-(16 + fields_length) % 8)
        total = header_end + body_length
        if len(self._buffer) < total:
            return None
        raw = bytes(self._buffer[:total])
        del self._buffer[:total]
        header = _Reader(raw, little)
        header.pos = 12
        fields = dict(header.read("a(yv)"))
        count = fields.get(9, 0)
        fds, self._fds = self._fds[:count], self._fds[count:]
        body = []
        if fields.get(8):
            reader = _Reader(raw[header_end:], little, fds)
            body = [reader.read(type_code) for type_code in split_signature(fields[8])]
        return Message(raw[1], serial, fields, body)

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass
