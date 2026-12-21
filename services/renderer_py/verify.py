"""Check one replacement against the recipe approved before the grant.

Discard the candidate even when its pixels match. Its encoding can carry hidden
data. On success, release only the host render in verdict.release_png.
The command line reports metadata only.
"""

import argparse
import json
import re
import struct
import sys
import zlib
from dataclasses import dataclass, field
from functools import lru_cache
from io import BytesIO
from pathlib import Path

from PIL import Image

from .card_core import render_core
from .greetings import check, is_approved
from .render import (
    SIZE,
    SIZES,
    BundledRecipe,
    bundled_recipe,
    decode_photo,
    digest,
    read_json,
    render,
    validate,
)

try:
    import cv2
    import numpy as np
except (ImportError, OSError):
    cv2 = None

SIGNATURE = b"\x89PNG\r\n\x1a\n"
MAX_FILE = 16 * 1024 * 1024
HASH_LIMIT = 8


def inspect_png(data, size=SIZE):
    """Return errors and a stripped candidate for decoding only. Never release it."""
    header = struct.pack(">IIBBBBB", *size, 8, 2, 0, 0, 0)
    stride = size[0] * 3 + 1
    raw_size = stride * size[1]
    if len(data) > MAX_FILE or not data.startswith(SIGNATURE):
        return ["container:signature-or-size"], None
    errors = []
    offset = len(SIGNATURE)
    parts = [SIGNATURE]
    compressed = bytearray()
    ended = False
    for index in range(4096):
        if offset + 12 > len(data):
            return errors + ["container:truncated"], None
        length, kind = struct.unpack_from(">I4s", data, offset)
        end = offset + 12 + length
        if end > len(data):
            return errors + ["container:length"], None
        payload = data[offset + 8 : end - 4]
        if zlib.crc32(data[offset + 4 : end - 4]) != struct.unpack_from(">I", data, end - 4)[0]:
            return errors + ["container:crc"], None
        if index == 0:
            if kind != b"IHDR" or payload != header:
                return ["container:header"], None
        elif kind == b"IDAT":
            if ended:
                errors.append("container:split-stream")
            compressed.extend(payload)
        elif kind == b"IEND":
            if length or not compressed:
                return errors + ["container:IEND"], None
            if end != len(data):
                errors.append("container:trailing")
            parts.append(data[offset:end])
            break
        else:
            # This also rejects EXIF, profiles, text, private chunks and animations.
            label = kind.decode("ascii") if kind.isalpha() else "unknown"
            errors.append("container:" + label)
            ended = bool(compressed)
            offset = end
            continue
        parts.append(data[offset:end])
        offset = end
    else:
        return errors + ["container:chunk-limit"], None
    stream = zlib.decompressobj()
    try:
        pixels = stream.decompress(compressed, raw_size + 1)
    except zlib.error:
        return errors + ["container:deflate"], None
    if stream.unused_data:
        return errors + ["container:deflate-trailing"], None
    if not stream.eof:
        return errors + ["container:deflate-incomplete"], None
    if len(pixels) != raw_size or stream.unconsumed_tail:
        return errors + ["container:extra-or-missing-data"], None
    if any(value > 4 for value in pixels[::stride]):
        return errors + ["container:filter"], None
    return errors, b"".join(parts)


def phash(gray):
    tile = cv2.resize(gray, (32, 32), interpolation=cv2.INTER_AREA)
    coefficients = cv2.dct(tile.astype(np.float32))[:8, :8].flatten()[1:]
    return int.from_bytes(np.packbits(coefficients > np.median(coefficients)).tobytes(), "big")


def nearest_crop(gray, photo):
    """Search a fixed grid independent of the reference pixel comparison."""
    source = np.asarray(decode_photo(photo).convert("L"))
    h, w = source.shape
    hashes = {phash(source)}
    for side in (min(h, w), min(h, w) // 2, min(h, w) // 4):
        if side < 1:
            continue
        for x in (0, (w - side) // 2, w - side):
            for y in (0, (h - side) // 2, h - side):
                hashes.add(phash(source[y : y + side, x : x + side]))
    height, width = gray.shape
    best = 64
    for side in (144, 288, 576, 960, 1200):
        if side > min(height, width):
            continue
        xs = {*range(0, width - side + 1, side // 2), (width - side) // 2, width - side}
        ys = {*range(0, height - side + 1, side // 2), (height - side) // 2, height - side}
        for x in xs:
            for y in ys:
                candidate = phash(gray[y : y + side, x : x + side])
                best = min(best, min((candidate ^ h).bit_count() for h in hashes))
    return best


def faces(gray):
    model = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    if model.empty():
        raise RuntimeError("missing face cascade")
    small = cv2.resize(gray, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)
    return model.detectMultiScale(small, scaleFactor=1.1, minNeighbors=5, minSize=(28, 28))


def diagnostics(image, compare_photo):
    if cv2 is None:
        return {
            "faces": "unavailable",
            "phash": "not run" if compare_photo is None else "unavailable",
        }
    gray = np.asarray(image.convert("L"))
    flags = {}
    try:
        flags["faces"] = len(faces(gray))
    except (RuntimeError, cv2.error):
        flags["faces"] = "unavailable"
    if compare_photo is None:
        flags["phash"] = "not run"
    else:
        try:
            distance = nearest_crop(gray, compare_photo)
            flags.update(phash=distance <= HASH_LIMIT, distance=distance)
        except (OSError, ValueError, cv2.error, Image.DecompressionBombError):
            flags["phash"] = "unavailable"
    return flags


@dataclass(frozen=True)
class Verdict:
    """png_sha256 identifies the candidate. release_sha256 covers only release_png."""

    png_sha256: str
    errors: tuple[str, ...]
    flags: dict
    release_png: bytes | None = field(default=None, repr=False)
    release_sha256: str | None = None

    @property
    def ok(self) -> bool:
        return not self.errors

    @property
    def check(self) -> str:
        return self.errors[0] if self.errors else "release"


def check_manifest(record, withdrawn, png_sha256):
    """Select a bundled recipe by name. Never render the candidate's recipe."""
    try:
        named = json.dumps(record, ensure_ascii=False).lower()
    except (TypeError, ValueError, RecursionError):
        return ["manifest"], None
    errors = []
    if any(key in named for key in withdrawn):
        errors.append("withdrawn")
    if type(record) is not dict or set(record) != {"recipe", "png_sha256"}:
        return errors + ["manifest"], None
    claimed = record["png_sha256"]
    if not isinstance(claimed, str) or claimed.lower() != png_sha256:
        errors.append("digest")
    recipe = record["recipe"]
    try:
        validate(recipe)
    except ValueError:
        if type(recipe) is dict and "greeting" in recipe and check(recipe["greeting"]):
            return errors + ["unapproved-recipe"], None
        return errors + ["manifest-recipe"], None
    try:
        approved = bundled_recipe(recipe["template"])
        allowed = is_approved(recipe)
    except Exception:
        return errors + ["reference-unavailable"], None
    if not allowed:
        errors.append("unapproved-recipe")
    line = recipe["greeting"] if allowed else approved.recipe["greeting"]
    return errors, (approved, line)


@lru_cache(maxsize=8)
def _reference_pixels(
    approved: BundledRecipe, greeting: str, use_core: bool
) -> tuple[bytes, bytes]:
    """Cache the decoded RGB and the host PNG from the same clean render."""
    draw = render_core if use_core else render
    png = draw({**approved.recipe, "greeting": greeting})
    with Image.open(BytesIO(png), formats=("PNG",)) as expected:
        if expected.mode != "RGB" or expected.size != SIZES[approved.template]:
            raise ValueError("invalid reference image")
        return expected.tobytes(), png


def verify(
    card_bytes: bytes, manifest: dict, withdrawn_digests, *, compare_photo=None, use_core=False
) -> Verdict:
    """Check a replacement. The optional picture is only used for advisory flags.

    Discard the candidate. If verdict.ok, release only verdict.release_png.
    A blocked verdict has neither release bytes nor a release digest.
    """
    if not isinstance(card_bytes, bytes):
        return Verdict("", ("invalid-card",), {})
    png_sha256 = digest(card_bytes)
    try:
        withdrawn = tuple(withdrawn_digests)
    except Exception:
        withdrawn = ()
    if not withdrawn or any(
        not isinstance(h, str) or not re.fullmatch("[a-fA-F0-9]{64}", h) for h in withdrawn
    ):
        return Verdict(png_sha256, ("invalid-withdrawal-list",), {})
    withdrawn = {h.lower() for h in withdrawn}
    errors, selection = check_manifest(manifest, withdrawn, png_sha256)
    if selection is None:
        return Verdict(png_sha256, tuple(errors), {})
    approved, greeting = selection

    issues, stripped = inspect_png(card_bytes, SIZES[approved.template])
    errors.extend(issues)
    if stripped is None:
        return Verdict(png_sha256, tuple(errors), {})

    try:
        with Image.open(BytesIO(stripped), formats=("PNG",)) as candidate:
            pixels = candidate.copy()
        rgb = pixels.tobytes()
    except Exception:
        return Verdict(png_sha256, (*errors, "decode"), {})
    try:
        reference, host_png = _reference_pixels(approved, greeting, use_core)
    except Exception:
        return Verdict(png_sha256, (*errors, "reference-unavailable"), {})
    if rgb != reference:
        errors.append("pixels")

    try:
        if compare_photo is not None and digest(compare_photo) not in withdrawn:
            flags = diagnostics(pixels, None)
            flags["phash"] = "wrong comparison photo"
        else:
            flags = diagnostics(pixels, compare_photo)
    except Exception:
        # Detector failures must leave the decision unchanged.
        flags = {"phash": "unavailable", "faces": "unavailable"}
    if errors:
        return Verdict(png_sha256, tuple(errors), flags)
    return Verdict(png_sha256, (), flags, release_png=host_png, release_sha256=digest(host_png))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--card", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--withdrawn", action="append", required=True, metavar="SHA256")
    args = parser.parse_args()
    try:
        with args.card.open("rb") as card:
            data = card.read(MAX_FILE + 1)
        if len(data) > MAX_FILE:
            result = {"ok": False, "check": "container:signature-or-size"}
        else:
            verdict = verify(data, read_json(args.manifest), args.withdrawn)
            result = {
                "ok": verdict.ok,
                "check": verdict.check,
                "errors": verdict.errors,
                "flags": verdict.flags,
                "png_sha256": verdict.png_sha256,
                "release_sha256": verdict.release_sha256,
            }
    except (OSError, ValueError, RecursionError):
        result = {"ok": False, "check": "unreadable-or-invalid-input"}
    print(json.dumps(result, sort_keys=True))
    if not result["ok"]:
        print(result["check"], file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
