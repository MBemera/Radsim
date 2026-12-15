"""Screen frames: change detection, scaling and encoding.

Speed matters most here. A computer-use step is "act, wait until the
screen stops changing, look". Waiting with a fixed sleep wastes time on
fast apps and is too short on slow ones, so we watch the screen and
stop as soon as it is still. Row checksums make each look cost a few
milliseconds, and only the changed rows get a closer comparison.

Pillow is used when present (better scaling, JPEG and WebP). Without it,
an integer-step scaler and a standard-library PNG encoder are used.
"""

import struct
import zlib

try:  # Optional, faster and nicer scaling/encoding.
    from PIL import Image as _PILImage
except ImportError:  # pragma: no cover - depends on environment
    _PILImage = None

COLUMN_CHUNKS = 32


class Frame:
    """One raw capture of the screen."""

    __slots__ = ("width", "height", "raw", "stride", "pixel_format", "_row_sums")

    def __init__(self, width, height, raw, stride, pixel_format="BGRX"):
        self.width = width
        self.height = height
        self.raw = raw
        self.stride = stride
        self.pixel_format = pixel_format
        self._row_sums = None

    # -- change detection ------------------------------------------------------

    def row_sums(self):
        """Checksum of every pixel row (cached)."""
        if self._row_sums is None:
            raw = self.raw
            stride = self.stride
            span = self.width * 4
            crc = zlib.crc32
            self._row_sums = [crc(raw[y * stride : y * stride + span]) for y in range(self.height)]
        return self._row_sums

    def same_as(self, other):
        """True when the two frames show the same pixels."""
        if other is None or other.width != self.width or other.height != self.height:
            return False
        return self.row_sums() == other.row_sums()

    def changed_box(self, other, ignore=()):
        """Smallest (left, top, right, bottom) box that differs, or None.

        ignore: boxes to leave out, such as where the mouse pointer is
        drawn (some Wayland compositors paint it into the capture).
        """
        if other is None or other.width != self.width or other.height != self.height:
            return (0, 0, self.width, self.height)
        mine = self.row_sums()
        theirs = other.row_sums()
        rows = [y for y in range(self.height) if mine[y] != theirs[y]]
        if not rows:
            return None
        if ignore:
            return self._changed_box_ignoring(other, rows, ignore)
        chunk = max(1, -(-self.width // COLUMN_CHUNKS))
        left, right = self.width, 0
        for y in rows:
            a = self.raw[y * self.stride : y * self.stride + self.width * 4]
            b = other.raw[y * other.stride : y * other.stride + other.width * 4]
            for start in range(0, self.width, chunk):
                end = min(self.width, start + chunk)
                if a[start * 4 : end * 4] != b[start * 4 : end * 4]:
                    left = min(left, start)
                    break
            for start in range((self.width - 1) // chunk * chunk, -1, -chunk):
                end = min(self.width, start + chunk)
                if a[start * 4 : end * 4] != b[start * 4 : end * 4]:
                    right = max(right, end)
                    break
        return (left, rows[0], right, rows[-1] + 1)

    def _changed_box_ignoring(self, other, rows, ignore, chunk=16):
        left, right, top, bottom = self.width, 0, None, None
        width = self.width
        for y in rows:
            skips = sorted((max(0, l), min(width, r)) for l, t, r, b in ignore if t <= y < b and l < r)
            a = self.raw[y * self.stride : y * self.stride + width * 4]
            b = other.raw[y * other.stride : y * other.stride + width * 4]
            # The parts of the row outside the pointer boxes.
            segments, cursor = [], 0
            for l, r in skips:
                if l > cursor:
                    segments.append((cursor, l))
                cursor = max(cursor, r)
            if cursor < width:
                segments.append((cursor, width))
            found = False
            for seg_start, seg_end in segments:
                if a[seg_start * 4 : seg_end * 4] == b[seg_start * 4 : seg_end * 4]:
                    continue
                found = True
                for start in range(seg_start, seg_end, chunk):
                    end = min(seg_end, start + chunk)
                    if a[start * 4 : end * 4] != b[start * 4 : end * 4]:
                        left = min(left, start)
                        break
                for start in range(seg_end - 1 - (seg_end - 1 - seg_start) % chunk, seg_start - 1, -chunk):
                    end = min(seg_end, start + chunk)
                    if a[start * 4 : end * 4] != b[start * 4 : end * 4]:
                        right = max(right, end)
                        break
            if found:
                top = y if top is None else top
                bottom = y + 1
        if top is None:
            return None
        return (left, top, right, bottom)

    def pixel(self, x, y):
        """(r, g, b) at a screen point."""
        offset = y * self.stride + x * 4
        b, g, r = self.raw[offset], self.raw[offset + 1], self.raw[offset + 2]
        if self.pixel_format == "RGBX":
            r, b = b, r
        return r, g, b

    # -- scaling and encoding -------------------------------------------------

    def encode(self, max_side=1280, image_format="png", quality=70):
        """Scale so the longest side is at most max_side, then encode.

        Returns (bytes, media_type, out_width, out_height).
        """
        scale = min(1.0, max_side / max(self.width, self.height))
        if _PILImage is not None:
            return self._encode_pil(scale, image_format, quality)
        return self._encode_stdlib(scale)

    def _encode_pil(self, scale, image_format, quality):
        import io

        image = _PILImage.frombuffer(
            "RGB", (self.width, self.height), self.raw, "raw", self.pixel_format, self.stride, 1
        )
        if scale < 1.0:
            size = (max(1, round(self.width * scale)), max(1, round(self.height * scale)))
            factor = self.width / size[0]
            if abs(factor - round(factor)) < 1e-6 and self.height / size[1] == factor:
                image = image.reduce(int(round(factor)))  # exact 2x/3x: fastest and sharp
            else:
                # BOX averages every source pixel: fast and keeps thin text legible.
                image = image.resize(size, _PILImage.BOX)
        buffer = io.BytesIO()
        if image_format == "jpeg":
            image.save(buffer, "JPEG", quality=quality, optimize=False)
            media_type = "image/jpeg"
        elif image_format == "webp":
            image.save(buffer, "WEBP", quality=quality, method=0)
            media_type = "image/webp"
        else:
            image.save(buffer, "PNG", compress_level=1)
            media_type = "image/png"
        return buffer.getvalue(), media_type, image.width, image.height

    def _encode_stdlib(self, scale):
        step = 1 if scale >= 1.0 else max(1, round(1 / scale))
        while step > 1 and max(self.width, self.height) / step > max(self.width, self.height) * scale + 1:
            step -= 1
        out_w = self.width // step
        out_h = self.height // step
        rgb = self.to_rgb(step)
        return encode_png(rgb, out_w, out_h), "image/png", out_w, out_h

    def to_rgb(self, step=1):
        """Packed RGB bytes, keeping every step-th pixel in each direction."""
        out_w = self.width // step
        span = out_w * step * 4
        rows = b"".join(self.raw[y * self.stride : y * self.stride + span] for y in range(0, (self.height // step) * step, step))
        rgb = bytearray(out_w * (self.height // step) * 3)
        stride = 4 * step
        red, blue = (2, 0) if self.pixel_format == "BGRX" else (0, 2)
        rgb[0::3] = rows[red::stride]
        rgb[1::3] = rows[1::stride]
        rgb[2::3] = rows[blue::stride]
        return bytes(rgb)


def encode_png(rgb, width, height, level=1):
    """Encode packed RGB as PNG with the standard library only."""
    row = width * 3
    filtered = b"".join(b"\x00" + rgb[y * row : (y + 1) * row] for y in range(height))

    def chunk(tag, data):
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(filtered, level)) + chunk(b"IEND", b"")


def crop(frame, box):
    """Return a new Frame for (left, top, right, bottom) in screen pixels."""
    left, top, right, bottom = box
    left = max(0, min(frame.width - 1, left))
    top = max(0, min(frame.height - 1, top))
    right = max(left + 1, min(frame.width, right))
    bottom = max(top + 1, min(frame.height, bottom))
    width = right - left
    rows = b"".join(
        frame.raw[y * frame.stride + left * 4 : y * frame.stride + right * 4] for y in range(top, bottom)
    )
    return Frame(width, bottom - top, rows, width * 4, frame.pixel_format)
