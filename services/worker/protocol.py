"""One JSON line and an optional byte string with a big-endian length."""

import json
import struct

from services.api.images import MAX_BYTES
from services.api.service import Busy, PhotoTooLarge, UnknownCard, UnknownRequest, WrongState
from services.renderer_py.verify import MAX_FILE

MAX_CARD_BYTES = MAX_FILE
MAX_LINE = 64 * 1024
ERRORS = {
    cls.__name__: cls
    for cls in (Busy, PhotoTooLarge, UnknownCard, UnknownRequest, WrongState, ValueError)
}


def encode(data):
    line = json.dumps(data, allow_nan=False, separators=(",", ":")).encode() + b"\n"
    if len(line) > MAX_LINE:
        raise ValueError("Line too long.")
    return line


def read_line(reader):
    line = reader.readline(MAX_LINE + 1)
    if len(line) > MAX_LINE or (line and not line.endswith(b"\n")):
        raise ValueError("Invalid line.")
    return line


def frame(data, *, limit=MAX_BYTES):
    if len(data) > limit:
        raise ValueError("Frame too long.")
    return struct.pack("!I", len(data)) + data


def read_frame(reader, *, limit=MAX_BYTES):
    header = reader.read(4)
    if len(header) != 4:
        raise ValueError("Missing frame length.")
    size = int.from_bytes(header, "big")
    if size > limit:
        raise ValueError("Frame too long.")
    data = reader.read(size)
    if len(data) != size:
        raise ValueError("Incomplete frame.")
    return data
