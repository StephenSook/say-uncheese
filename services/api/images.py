"""Keep validated drawings intact. Rebuild owner photos from oriented pixels."""

import struct
import zlib
from io import BytesIO
from threading import BoundedSemaphore

from PIL import Image, ImageOps

from .service import Busy, PhotoTooLarge

MAX_BYTES = 2 * 1024 * 1024
MAX_PHOTO_BYTES = 8 * 1024 * 1024
MAX_PHOTO_SIDE = 4096
# The post-v1 window spans x=119 to x=1381 in renderer_py/artwork.py.
PHOTO_OUTPUT_SIDE = 1262
MAX_PIXELS = 2048 * 2048
_BLOCK = 64 * 1024
_DECODE_SLOTS = BoundedSemaphore(2)
_SIGNATURE = b"\x89PNG\r\n\x1a\n"
# Start column, start row, column step and row step for each Adam7 pass.
_ADAM7 = (
    (0, 0, 8, 8),
    (4, 0, 8, 8),
    (0, 4, 4, 8),
    (2, 0, 4, 4),
    (0, 2, 2, 4),
    (1, 0, 2, 2),
    (0, 1, 1, 2),
)


def _raw_size(header: bytes, *, photo: bool) -> int:
    if len(header) != 13:
        raise ValueError("ihdr")
    w, h, depth, color, compression, filtering, interlace = struct.unpack(">IIBBBBB", header)
    side = MAX_PHOTO_SIDE if photo else 2048
    if not (0 < w <= side and 0 < h <= side) or (not photo and w * h > MAX_PIXELS):
        raise ValueError("dimensions")
    depths = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}
    if compression or filtering or interlace > 1 or depth not in depths.get(color, ()):
        raise ValueError("ihdr")
    bits = depth * {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color]
    size = 0
    for x, y, dx, dy in _ADAM7 if interlace else [(0, 0, 1, 1)]:
        columns = len(range(x, w, dx))
        rows = len(range(y, h, dy))
        if columns:
            # One filter byte per row. Packed pixels end at a byte boundary.
            size += rows * (1 + (columns * bits + 7) // 8)
    return size


def _check_stream(compressed: bytearray, size: int) -> None:
    stream = zlib.decompressobj()
    count = 0
    try:
        for offset in range(0, len(compressed), _BLOCK):
            pending = compressed[offset : offset + _BLOCK]
            while pending:
                limit = min(_BLOCK, size + 1 - count)
                count += len(stream.decompress(pending, max_length=limit))
                if count > size:
                    raise ValueError("inflate")
                if stream.unused_data:
                    raise ValueError("deflate")
                pending = stream.unconsumed_tail
    except zlib.error:
        raise ValueError("deflate") from None
    if count != size or not stream.eof:
        raise ValueError("deflate")


def _inspect(data: bytes, *, photo: bool = False) -> None:
    if len(data) > (MAX_PHOTO_BYTES if photo else MAX_BYTES):
        raise ValueError("size")
    if not data.startswith(_SIGNATURE):
        raise ValueError("signature")
    pos = len(_SIGNATURE)
    size = None
    compressed = bytearray()
    seen = set()
    chunks = 0
    while pos < len(data):
        chunks += 1
        if not photo and chunks > 256:
            raise ValueError("too_many_chunks")
        if pos + 12 > len(data):
            raise ValueError("truncated")
        length, kind = struct.unpack_from(">I4s", data, pos)
        end = pos + 12 + length
        if end > len(data):
            raise ValueError("truncated")
        if zlib.crc32(data[pos + 4 : end - 4]) != struct.unpack_from(">I", data, end - 4)[0]:
            raise ValueError("crc")
        payload = data[pos + 8 : end - 4]
        if kind == b"IHDR":
            if size is not None:
                raise ValueError("duplicate_ihdr")
            size = _raw_size(payload, photo=photo)
        elif size is None:
            raise ValueError("ihdr")
        elif kind in (b"PLTE", b"tRNS"):
            if kind in seen or b"IDAT" in seen or b"tRNS" in seen:
                raise ValueError("chunk")
        elif kind == b"IDAT":
            if not length and not photo:
                raise ValueError("empty_idat")
            compressed.extend(payload)
        elif kind == b"IEND":
            if length:
                raise ValueError("iend")
            if end != len(data):
                if data[end + 4 : end + 8] == b"IEND":
                    raise ValueError("duplicate_iend")
                raise ValueError("trailing")
            if not compressed:
                raise ValueError("idat")
            _check_stream(compressed, size)
            return
        elif not photo or not kind[:1].islower() or kind in (b"acTL", b"fcTL", b"fdAT"):
            raise ValueError("chunk")
        seen.add(kind)
        pos = end
    raise ValueError("missing_iend")


def validate_png(data: bytes) -> bytes:
    """Raise ValueError with a public reason code for an invalid picture."""
    if not _DECODE_SLOTS.acquire(timeout=5):
        raise Busy
    try:
        _inspect(data)
        try:
            with Image.open(BytesIO(data), formats=("PNG",)) as image:
                image.load()
        except Exception:
            raise ValueError("decode") from None
        return data
    finally:
        _DECODE_SLOTS.release()


def photo_png(data: bytes, media: str) -> tuple[bytes, tuple[int, int]]:
    """Decode only the advertised format. Never forward the original file."""
    if not _DECODE_SLOTS.acquire(timeout=5):
        raise Busy
    try:
        fmt = {"image/jpeg": "JPEG", "image/png": "PNG"}[media]
        if fmt == "PNG":
            _inspect(data, photo=True)
        with Image.open(BytesIO(data), formats=(fmt,)) as image:
            if max(image.size) > MAX_PHOTO_SIDE or getattr(image, "n_frames", 1) != 1:
                raise ValueError
            image.load()
            ImageOps.exif_transpose(image, in_place=True)
            with image.convert("RGB") as pixels:
                # convert copies info, including ICC, transparency and EXIF.
                pixels.info.clear()
                pixels.thumbnail((PHOTO_OUTPUT_SIDE, PHOTO_OUTPUT_SIDE), Image.Resampling.LANCZOS)
                out = BytesIO()
                pixels.save(out, "PNG")
                size = pixels.size
    except Exception:
        raise ValueError("photo") from None
    finally:
        _DECODE_SLOTS.release()
    if out.tell() > MAX_BYTES:
        raise PhotoTooLarge
    return out.getvalue(), size
