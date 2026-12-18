"""Build every picture in memory."""

import struct
import tracemalloc
import zlib
from io import BytesIO
from unittest.mock import patch

import pytest
from PIL import Image

SIGNATURE = b"\x89PNG\r\n\x1a\n"


def chunk(kind, data=b""):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def header(w=1, h=1, interlace=0):
    return chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, interlace))


PIXEL = chunk(b"IDAT", zlib.compress(bytes(4)))
END = chunk(b"IEND")
PNG = SIGNATURE + header() + PIXEL + END


def check(data):
    from services.api.images import validate_png

    return validate_png(data)


def test_chunk_count():
    pixels = zlib.compress(bytes(301), level=0)

    def split(n):
        singles = b"".join(chunk(b"IDAT", bytes([b])) for b in pixels[:n])
        return SIGNATURE + header(100) + singles + chunk(b"IDAT", pixels[n:]) + END

    check(split(253))
    with pytest.raises(ValueError, match="^too_many_chunks$"):
        check(split(254))


def test_empty_idat():
    with pytest.raises(ValueError, match="^empty_idat$"):
        check(SIGNATURE + header() + chunk(b"IDAT") + PIXEL + END)


@pytest.mark.parametrize("mode", ["1", "L", "P", "RGB", "RGBA", "I;16"])
def test_original_picture(mode):
    out = BytesIO()
    image = Image.new(mode, (9, 3))
    if mode == "P":
        image.putpalette([0, 0, 0, 255, 255, 255])
        image.info["transparency"] = 0
    image.save(out, format="PNG")
    data = out.getvalue()
    assert check(data) is data


def test_pixel_limit_before_pillow():
    out = BytesIO()
    Image.new("1", (2048, 2048)).save(out, format="PNG")
    caps = []
    original = Image.open
    previous = Image.MAX_IMAGE_PIXELS

    def observe(*args, **kwargs):
        caps.append(Image.MAX_IMAGE_PIXELS)
        return original(*args, **kwargs)

    with patch.object(Image, "open", observe):
        check(out.getvalue())
        with pytest.raises(ValueError, match="^dimensions$"):
            check(SIGNATURE + header(2048, 2049) + PIXEL + END)
    assert caps == [previous]


def test_interlaced_and_split():
    pixels = zlib.compress(bytes(4))
    parts = chunk(b"IDAT", pixels[:3]) + chunk(b"IDAT", pixels[3:])
    check(SIGNATURE + header(interlace=1) + parts + END)


@pytest.mark.parametrize("data", [b"<svg/>", b"\xff\xd8\xff", b"GIF89a", b"<html>", b"text"])
def test_wrong_format(data):
    with pytest.raises(ValueError, match="^signature$"):
        check(data)


@pytest.mark.parametrize("kind", [b"tEXt", b"iTXt", b"zTXt", b"eXIf", b"iCCP", b"acTL", b"xxXx"])
def test_chunk_allowlist(kind):
    with pytest.raises(ValueError, match="^chunk$"):
        check(SIGNATURE + header() + PIXEL + chunk(kind, b"extra") + END)


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        (PNG + b"x", "trailing"),
        (PNG + END, "duplicate_iend"),
        (SIGNATURE + header() + header() + PIXEL + END, "duplicate_ihdr"),
        (PNG[:-1] + bytes([PNG[-1] ^ 1]), "crc"),
        (PNG[:-1], "truncated"),
        (PNG[:-12], "missing_iend"),
        (SIGNATURE + PIXEL + END, "ihdr"),
        (SIGNATURE + header() + END, "idat"),
        (SIGNATURE + header() + chunk(b"IDAT", b"bad") + END, "deflate"),
        (SIGNATURE + header() + PIXEL + PIXEL + END, "deflate"),
        (SIGNATURE + header() + chunk(b"IDAT", zlib.compress(b"\x05abc")) + END, "decode"),
        (PNG.ljust(2 * 1024 * 1024 + 1, b"x"), "size"),
    ],
    ids=lambda value: "png" if isinstance(value, bytes) else value,
)
def test_bad_container(data, reason):
    with pytest.raises(ValueError, match=f"^{reason}$"):
        check(data)


@pytest.mark.parametrize("w,h", [(0, 1), (1, 0), (2049, 1), (1, 2049), (2049, 2049)])
def test_dimensions(w, h):
    with pytest.raises(ValueError, match="^dimensions$"):
        check(SIGNATURE + header(w, h) + PIXEL + END)


def test_excess_inflate_stops_after_one_extra_byte():
    compressed = zlib.compress(bytes(8 * 1024 * 1024))
    data = SIGNATURE + header() + chunk(b"IDAT", compressed) + END
    stream = zlib.decompressobj()
    with (
        patch.object(zlib, "decompressobj", return_value=stream),
        patch.object(Image, "open") as decoder,
        pytest.raises(ValueError, match="^inflate$"),
    ):
        check(data)
    decoder.assert_not_called()
    assert len(stream.unconsumed_tail) > len(compressed) // 2


def test_peak_decode_memory():
    ihdr = chunk(b"IHDR", struct.pack(">IIBBBBB", 2048, 2048, 16, 6, 0, 0, 0))
    compressed = zlib.compress(bytes(2048 * (1 + 2048 * 8)))
    data = SIGNATURE + ihdr + chunk(b"IDAT", compressed) + END
    tracemalloc.start()
    try:
        assert check(data) is data
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    print(f"Peak traced bytes: {peak}")
    assert peak < 40 * 1024 * 1024


def test_all_adam7_passes():
    passes = [(1, 1), (1, 1), (2, 1), (2, 2), (4, 2), (4, 4), (8, 4)]
    raw = b"".join(bytes(1 + 3 * width) * height for width, height in passes)
    data = SIGNATURE + header(8, 8, interlace=1) + chunk(b"IDAT", zlib.compress(raw)) + END
    assert check(data) is data


def test_palette_order():
    ihdr = chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 3, 0, 0, 0))
    palette = chunk(b"PLTE", bytes(3))
    alpha = chunk(b"tRNS", b"\x80")
    pixels = chunk(b"IDAT", zlib.compress(bytes(2)))
    check(SIGNATURE + ihdr + palette + alpha + pixels + END)
    for parts in [
        palette + palette + pixels,
        palette + pixels + alpha,
        pixels + palette,
        alpha + palette + pixels,
    ]:
        with pytest.raises(ValueError, match="^chunk$"):
            check(SIGNATURE + ihdr + parts + END)
