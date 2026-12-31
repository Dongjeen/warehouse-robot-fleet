"""Floor-plan uploads: only PNG and JPEG, recognised by their first bytes (not by the
file name or the Content-Type the browser claims). SVG is refused because it can carry script."""

from __future__ import annotations

import struct

MAX_BYTES = 8 * 1024 * 1024
MAX_SIDE_PX = 12_000


class ImageError(ValueError):
    pass


def inspect_image(data: bytes) -> tuple[str, int, int]:
    """Return (content_type, width_px, height_px) or raise ImageError."""
    if len(data) > MAX_BYTES:
        raise ImageError(f"file is larger than {MAX_BYTES // (1024 * 1024)} MB")
    if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24 and data[12:16] == b"IHDR":
        w, h = struct.unpack(">II", data[16:24])
        kind = "image/png"
    elif data.startswith(b"\xff\xd8"):
        w, h = _jpeg_size(data)
        kind = "image/jpeg"
    else:
        raise ImageError("only PNG or JPEG floor plans are accepted")
    if not (0 < w <= MAX_SIDE_PX and 0 < h <= MAX_SIDE_PX):
        raise ImageError(f"image must be at most {MAX_SIDE_PX} px on each side")
    return kind, w, h


def _jpeg_size(data: bytes) -> tuple[int, int]:
    i = 2
    while i + 9 < len(data):
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:  # markers without a length
            i += 2
            continue
        (length,) = struct.unpack(">H", data[i + 2:i + 4])
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):  # start of frame
            h, w = struct.unpack(">HH", data[i + 5:i + 9])
            return w, h
        i += 2 + length
    raise ImageError("could not read the JPEG size")
