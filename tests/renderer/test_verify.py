"""Recompute the candidate digest so the other checks must catch each change."""

import base64
import json
import struct
import subprocess
import sys
import zlib
from io import BytesIO
from unittest.mock import Mock

import cv2
import numpy as np
import piexif
import pytest
from PIL import Image, ImageOps

from services.renderer_py import render as cards
from services.renderer_py import verify as gate

from .fixtures import CARDS, ITEMS, RECIPES, snowman, stripes

ATTACKS = [
    ("crop", "pixels"),
    ("mirror", "pixels"),
    ("alpha", "pixels"),
    ("thumbnail", "container:eXIf"),
    ("appended", "container:trailing"),
    ("base64", "container:tEXt"),
]


@pytest.fixture(scope="session")
def photo():
    return snowman()


@pytest.fixture(scope="session")
def clean():
    recipe = cards.read_json(RECIPES / "globe.json")
    return recipe, cards.render(recipe)


def check(data, recipe, photo):
    result = gate.verify(
        data, cards.manifest(recipe, data), [cards.digest(photo)], compare_photo=photo
    )
    assert isinstance(result, gate.Verdict)
    assert result.png_sha256 == cards.digest(data)
    assert "digest" not in result.errors
    return result


def summary(name, result):
    flags = result.flags
    print(
        f"{name}: {result.check} phash={flags['phash']} "
        f"distance={flags['distance']} faces={flags['faces']}"
    )
    assert type(flags["faces"]) is int and type(flags["phash"]) is bool


@pytest.mark.parametrize("name", ITEMS)
def test_release(name, photo):
    recipe = cards.read_json(RECIPES / f"{name}.json")
    if name in CARDS:
        for source in (photo, stripes()):
            key = cards.digest(source)
            initial = cards.render(cards.grant(recipe, key), {key: source})
            assert gate.inspect_png(initial)[0] == []
    png = cards.render(recipe)
    result = check(png, recipe, photo)
    summary(name, result)
    assert result.ok and not result.errors and result.check == "release"


def chunk(kind, payload):
    return (
        struct.pack(">I", len(payload))
        + kind
        + payload
        + struct.pack(">I", zlib.crc32(kind + payload))
    )


def insert(data, kind, payload):
    return data[:33] + chunk(kind, payload) + data[33:]


def contaminate(name, png, photo):
    canvas = Image.open(BytesIO(png)).copy()
    source = cards.decode_photo(photo)
    if name == "crop":
        w, h = source.size
        radius = min(w, h) // 8
        piece = source.crop((w // 2 - radius, h // 2 - radius, w // 2 + radius, h // 2 + radius))
        canvas.paste(piece.resize((144, 144)), (288, 432))
    elif name == "mirror":
        piece = source
        canvas.paste(ImageOps.mirror(piece).resize((576, 576)), (462, 762))
    elif name == "alpha":
        canvas = Image.blend(canvas, ImageOps.fit(source, canvas.size), 0.10)
    elif name == "thumbnail":
        out = BytesIO()
        source.thumbnail((144, 144))
        source.save(out, format="JPEG")
        exif = piexif.dump({"0th": {}, "1st": {}, "thumbnail": out.getvalue()})
        thumb = piexif.load(exif)["thumbnail"]
        with Image.open(BytesIO(thumb)) as decoded:
            decoded.load()
            assert decoded.format == "JPEG" and decoded.size == source.size
        return insert(png, b"eXIf", exif[6:])
    elif name == "appended":
        return png + photo
    elif name == "base64":
        return insert(png, b"tEXt", b"note\0" + base64.b64encode(photo))
    else:
        raise AssertionError(name)
    return cards.encode(canvas)


@pytest.mark.parametrize("name,expected", ATTACKS)
def test_contamination(clean, photo, name, expected):
    recipe, png = clean
    dirty = contaminate(name, png, photo)
    assert dirty != png
    result = check(dirty, recipe, photo)
    summary(name, result)
    assert not result.ok and result.errors == (expected,) and result.check == expected


def test_secondary_positive_controls(photo):
    gray = np.asarray(cards.decode_photo(photo).convert("L"))
    boxes = gate.faces(gray)
    print(f"snowman face detections: {len(boxes)}")
    assert all(len(box) == 4 for box in boxes)
    tile = cv2.resize(gray, (144, 144), interpolation=cv2.INTER_AREA)
    assert gate.nearest_crop(tile, photo) <= gate.HASH_LIMIT


@pytest.mark.parametrize(
    "kind", [b"tEXt", b"zTXt", b"iTXt", b"eXIf", b"iCCP", b"tIME", b"acTL", b"vpAg"]
)
def test_extras(clean, photo, kind):
    recipe, png = clean
    payload = b"hidden\0\0" + zlib.compress(b"secret")
    if kind == b"iTXt":
        payload = b"label\0\0\0\0\0secret"
    data = insert(png, kind, payload)
    result = gate.verify(data, cards.manifest(recipe, data), [cards.digest(photo)])
    assert not result.ok and result.check == "container:" + kind.decode()
    assert result.check in result.errors


def test_bad_streams(clean):
    _, png = clean
    assert gate.inspect_png(png)[0] == []
    assert gate.inspect_png(png[:-1])[0] == ["container:truncated"]
    broken = png[:30] + bytes([png[30] ^ 1]) + png[31:]
    assert gate.inspect_png(broken)[0] == ["container:crc"]
    double = png[:-12] + chunk(b"IDAT", zlib.compress(b"extra")) + png[-12:]
    assert gate.inspect_png(double)[0] == ["container:deflate-trailing"]


@pytest.fixture(scope="module")
def scanlines(clean):
    with Image.open(BytesIO(clean[1])) as image:
        rgb = image.tobytes()
        stride = image.width * 3
    return b"".join(b"\0" + rgb[i : i + stride] for i in range(0, len(rgb), stride))


@pytest.mark.parametrize("problem", ["trailing", "incomplete"])
def test_deflate_end(clean, photo, scanlines, problem):
    recipe, png = clean
    stream = zlib.compress(scanlines)
    payload = stream + b"extra" if problem == "trailing" else stream[:-1]
    decoder = zlib.decompressobj()
    assert decoder.decompress(payload) == scanlines
    assert decoder.eof == (problem == "trailing")
    assert decoder.unused_data == (b"extra" if problem == "trailing" else b"")
    data = png[:33] + chunk(b"IDAT", payload) + png[-12:]
    result = check(data, recipe, photo)
    assert not result.ok and result.check == f"container:deflate-{problem}"
    assert result.release_png is None and result.release_sha256 is None


@pytest.mark.parametrize("encoding", ["compression", "split"])
def test_same_pixels_alternate_encoding(clean, photo, encoding):
    recipe, png = clean
    if encoding == "compression":
        out = BytesIO()
        Image.open(BytesIO(png)).save(out, "PNG", compress_level=1)
        data = out.getvalue()
    else:
        length, kind = struct.unpack_from(">I4s", png, 33)
        assert kind == b"IDAT" and length > 2
        payload = png[41 : 41 + length]
        parts = (payload[:1], payload[1:2], payload[2:])
        data = png[:33] + b"".join(chunk(kind, part) for part in parts) + png[45 + length :]
    assert data != png
    with Image.open(BytesIO(data)) as candidate, Image.open(BytesIO(png)) as original:
        assert candidate.tobytes() == original.tobytes()
    result = check(data, recipe, photo)
    assert result.ok and result.check == "release" and not result.errors
    assert result.release_png == png and result.release_png != data
    assert result.release_sha256 == cards.digest(png)


def test_stored_block_choice_cannot_change_release(clean, photo, scanlines):
    recipe, png = clean
    plain = check(png, recipe, photo)
    assert plain.ok
    candidates = []
    for bit in (0, 1):
        # Encode a bit by ending the first stored block at a chosen byte.
        boundary = 100 + bit
        encoder = zlib.compressobj(level=0)
        stream = encoder.compress(scanlines[:boundary]) + encoder.flush(zlib.Z_SYNC_FLUSH)
        stream += encoder.compress(scanlines[boundary:]) + encoder.flush()
        assert zlib.decompress(stream) == scanlines
        data = png[:33] + chunk(b"IDAT", stream) + png[-12:]
        assert data != png
        result = check(data, recipe, photo)
        assert result.ok
        candidates.append(result)
    assert candidates[0].png_sha256 != candidates[1].png_sha256
    for result in candidates:
        assert result.release_png == plain.release_png == png
        assert result.release_sha256 == plain.release_sha256 == cards.digest(png)


def test_blocked_has_no_release(clean, photo):
    recipe, png = clean
    result = check(contaminate("crop", png, photo), recipe, photo)
    assert not result.ok and result.check == "pixels"
    assert result.release_png is None and result.release_sha256 is None
    wrong = gate.verify(png, cards.manifest(recipe, b"wrong"), [cards.digest(photo)])
    assert not wrong.ok and wrong.check == "digest"
    assert wrong.release_png is None and wrong.release_sha256 is None


@pytest.mark.parametrize(
    ("field", "value"), [(8, 16), (9, 6), (12, 1)], ids=["depth", "rgba", "interlace"]
)
def test_wrong_header(clean, photo, field, value):
    recipe, png = clean
    header = bytearray(png[16:29])
    header[field] = value
    data = png[:8] + chunk(b"IHDR", bytes(header)) + png[33:]
    assert check(data, recipe, photo).errors == ("container:header",)


@pytest.mark.parametrize("delta", [-1, 0, 1])
def test_scanlines(clean, photo, delta):
    recipe, png = clean
    width, height = cards.SIZE
    stride = 1 + 3 * width
    raw = bytearray(stride * height + delta)
    if not delta:
        raw[-stride] = 5  # The last row has an invalid filter.
    data = png[:33] + chunk(b"IDAT", zlib.compress(raw)) + png[-12:]
    expected = "container:extra-or-missing-data" if delta else "container:filter"
    assert check(data, recipe, photo).errors == (expected,)


def test_one_pixel_bit(clean, photo):
    recipe, png = clean
    with Image.open(BytesIO(png)) as image:
        r, g, b = image.getpixel((0, 0))
        image.putpixel((0, 0), (r ^ 1, g, b))
        data = cards.encode(image)
    assert check(data, recipe, photo).errors == ("pixels",)


@pytest.mark.parametrize("template", ["../x", "globe-v1/../..", "/x"])
def test_template_escape(clean, photo, template):
    recipe, png = clean
    claim = cards.manifest(recipe, png)
    claim["recipe"] = {**recipe, "template": template}
    assert gate.verify(png, claim, [cards.digest(photo)]).errors == ("manifest-recipe",)


def test_uppercase_digest(clean, photo):
    recipe, png = clean
    claim = cards.manifest(recipe, png)
    claim["png_sha256"] = claim["png_sha256"].upper()
    assert gate.verify(png, claim, [cards.digest(photo)]).ok
    for bad in (None, 123, cards.digest(b"other").upper()):
        claim["png_sha256"] = bad
        assert gate.verify(png, claim, [cards.digest(photo)]).check == "digest"


@pytest.mark.parametrize("failure", ["render", "decode", "size"])
def test_reference_unavailable(clean, photo, monkeypatch, failure):
    gate._reference_pixels.cache_clear()
    recipe, png = clean
    broken = Mock(return_value=b"not a PNG")
    if failure == "render":
        broken.side_effect = RuntimeError("cannot render")
    elif failure == "size":
        broken.return_value = cards.encode(Image.new("RGB", (1, 1)))
    monkeypatch.setattr(gate, "render", broken)
    assert check(png, recipe, photo).errors == ("reference-unavailable",)
    broken.assert_called_once_with(recipe)


def test_reference_cache(clean, photo, monkeypatch, tmp_path):
    gate._reference_pixels.cache_clear()
    recipe, png = clean
    path = tmp_path / "globe.json"
    path.write_bytes((RECIPES / path.name).read_bytes())
    monkeypatch.setattr(cards, "RECIPES", tmp_path)
    spy = Mock(wraps=cards.render)
    monkeypatch.setattr(gate, "render", spy)
    first = check(png, recipe, photo)
    second = check(png, recipe, photo)
    assert first.ok and second.ok
    assert first.release_png == png and second.release_png is first.release_png
    spy.assert_called_once_with(recipe)
    path.write_bytes(path.read_bytes() + b"\n")
    assert check(png, recipe, photo).ok
    assert spy.call_count == 2
    changed = {**recipe, "greeting": "A new greeting"}
    path.write_text(json.dumps(changed))
    assert check(png, changed, photo).errors == ("pixels",)
    updated = cards.render(changed)
    result = check(updated, changed, photo)
    assert result.ok and result.release_png == updated
    assert result.release_sha256 == cards.digest(updated)
    assert spy.call_count == 3


def test_greeting_reference_cache(clean, photo):
    recipe, _ = clean
    first = {**recipe, "greeting": "Welcome to the neighbourhood!"}
    second = {**recipe, "greeting": "Glad you are here!"}
    a, b = cards.render(first), cards.render(second)
    gate._reference_pixels.cache_clear()
    assert check(a, first, photo).release_png == a
    assert check(b, second, photo).release_png == b
    assert check(a, first, photo).release_png == a
    assert gate._reference_pixels.cache_info().hits == 1
    assert check(a, second, photo).errors == ("pixels",)


@pytest.mark.parametrize("line", ["Smile for us", "", "Best wishes\n", "Snow \u2603 today"])
def test_refused_greeting(clean, photo, line):
    recipe, png = clean
    claim = cards.manifest(recipe, png)
    claim["recipe"] = {**recipe, "greeting": line}
    result = gate.verify(png, claim, [cards.digest(photo)])
    assert result.check == "unapproved-recipe" and result.release_png is None


def test_withdrawn_and_tampered(clean, photo):
    recipe, png = clean
    key = cards.digest(photo)
    claim = cards.manifest(cards.grant(recipe, key), png)
    result = gate.verify(png, claim, [key])
    print("withdrawn:", result.errors)
    assert not result.ok and result.check == "withdrawn"
    assert "unapproved-recipe" in result.errors
    claim = {**cards.manifest(recipe, png), "other": {"old": key.upper()}}
    assert "withdrawn" in gate.verify(png, claim, [key]).errors
    wrong = {**recipe, "greeting": "Look at the photo"}
    changed = cards.render(wrong)
    result = gate.verify(changed, cards.manifest(wrong, changed), [key])
    assert set(result.errors) == {"pixels", "unapproved-recipe"}
    claim = cards.manifest(recipe, b"previous")
    assert gate.verify(png, claim, [key]).check == "digest"
    assert "invalid-withdrawal-list" in gate.verify(png, claim, []).errors


def test_flags_only(clean, photo, monkeypatch):
    recipe, png = clean
    monkeypatch.setattr(gate, "diagnostics", lambda *_: {"faces": 1, "phash": True})
    assert check(png, recipe, photo).ok
    monkeypatch.setattr(gate, "diagnostics", lambda *_: 1 / 0)
    result = check(png, recipe, photo)
    assert result.ok and result.flags["phash"] == "unavailable"


def test_reference_uses_no_picture(clean, photo, monkeypatch):
    gate._reference_pixels.cache_clear()
    recipe, png = clean
    key = cards.digest(photo)

    def unexpected(*args, **kwargs):
        pytest.fail("unexpected picture read")

    for module in (cards, gate):
        monkeypatch.setattr(module, "decode_photo", unexpected)
    result = gate.verify(
        card_bytes=png, manifest=cards.manifest(recipe, png), withdrawn_digests={key.upper()}
    )
    assert result.ok and result.flags["phash"] == "not run"
    granted = cards.grant(recipe, cards.digest(stripes()))
    result = gate.verify(png, cards.manifest(granted, png), [key])
    assert not result.ok and result.check == "unapproved-recipe"


def test_invalid_card_type(clean, photo):
    recipe, png = clean
    result = gate.verify(None, cards.manifest(recipe, png), [cards.digest(photo)])
    assert not result.ok and result.check == "invalid-card"


def test_unreadable_withdrawals(clean, photo):
    recipe, png = clean

    def incomplete():
        yield cards.digest(photo)
        raise OSError("interrupted")

    result = gate.verify(png, cards.manifest(recipe, png), incomplete())
    assert not result.ok and result.check == "invalid-withdrawal-list"


def test_malformed_inputs(clean, photo):
    recipe, png = clean
    key = cards.digest(photo)
    claim = cards.manifest(recipe, png)
    for invalid in (None, [], ["bad"], [key, None]):
        assert gate.verify(png, claim, invalid).check == "invalid-withdrawal-list"
    for bad in (None, {}, {"recipe": [], "png_sha256": cards.digest(png)}):
        assert not gate.verify(png, bad, [key]).ok
    assert (
        gate.verify(b"", cards.manifest(recipe, b""), [key]).check == "container:signature-or-size"
    )


def test_cli(clean, photo, tmp_path):
    png = tmp_path / "card.png"
    record = png.with_suffix(".manifest.json")
    python = [sys.executable, "-B", "-m"]
    subprocess.run(
        [
            *python,
            "services.renderer_py.render",
            "--recipe",
            RECIPES / "globe.json",
            "--picture",
            "none",
            "--out",
            png,
        ],
        check=True,
    )
    assert png.read_bytes() == clean[1]
    cmd = [
        *python,
        "services.renderer_py.verify",
        "--card",
        png,
        "--manifest",
        record,
        "--withdrawn",
        cards.digest(photo),
    ]
    result = subprocess.run(cmd, capture_output=True, check=True)
    output = json.loads(result.stdout)
    assert output["ok"] and not result.stderr
    assert output["png_sha256"] == cards.digest(clean[1])
    assert output["release_sha256"] == cards.digest(clean[1])
    assert "release_png" not in output
    dirty = png.read_bytes() + photo
    png.write_bytes(dirty)
    record.write_text(json.dumps(cards.manifest(clean[0], dirty)))
    result = subprocess.run(cmd, capture_output=True)
    assert result.returncode == 1 and b"container:trailing" in result.stderr
    output = json.loads(result.stdout)
    assert output["png_sha256"] == cards.digest(dirty)
    assert output["release_sha256"] is None
    record.write_text('{"recipe": {}, "recipe": {}}')
    result = subprocess.run(cmd, capture_output=True)
    assert result.returncode == 1 and not json.loads(result.stdout)["ok"]
    assert b"unreadable-or-invalid-input" in result.stderr


def test_cli_oversize(clean, photo, tmp_path, monkeypatch, capsys):
    recipe, png = clean
    card = tmp_path / "card.png"
    record = tmp_path / "card.manifest.json"
    card.write_bytes(png)
    record.write_text(json.dumps(cards.manifest(recipe, png)))
    monkeypatch.setattr(gate, "MAX_FILE", len(png) - 2)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "verify",
            "--card",
            str(card),
            "--manifest",
            str(record),
            "--withdrawn",
            cards.digest(photo),
        ],
    )
    assert gate.main() == 1
    output = capsys.readouterr()
    assert "container:signature-or-size" in output.err
    # A digest of the prefix must not be reported as the digest of the whole file.
    assert "png_sha256" not in json.loads(output.out)


def test_missing_detector_library():
    script = """
import sys
sys.modules["cv2"] = None
from services.renderer_py import render, verify
recipe = render.approved_recipe("globe-v1")
png = render.render(recipe)
for data in (png, png + b"extra"):
    verdict = verify.verify(data, render.manifest(recipe, data), [render.digest(b"drawing")])
    print(verdict.check, verdict.flags["faces"])
"""
    run = subprocess.run([sys.executable, "-B", "-c", script], text=True, capture_output=True)
    assert run.returncode == 0, run.stderr
    assert run.stdout.splitlines() == ["release unavailable", "container:trailing unavailable"]
