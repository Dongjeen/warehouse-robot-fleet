import struct
import zlib

import pytest

from app.setup.images import ImageError, inspect_image


def png(w, h):
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IEND", b"")


def jpeg(w, h):
    sof = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, h, w, 1) + b"\x01\x11\x00"
    return b"\xff\xd8" + b"\xff\xe0" + struct.pack(">H", 4) + b"\x00\x00" + sof + b"\xff\xd9" + b"\x00" * 8


def test_png_and_jpeg_sizes():
    assert inspect_image(png(800, 480)) == ("image/png", 800, 480)
    assert inspect_image(jpeg(1024, 768)) == ("image/jpeg", 1024, 768)


@pytest.mark.parametrize("data", [b"<svg onload=alert(1)>", b"GIF89a....", b""])
def test_other_files_are_refused(data):
    with pytest.raises(ImageError):
        inspect_image(data)


def test_huge_dimensions_are_refused():
    with pytest.raises(ImageError):
        inspect_image(png(50_000, 10))
