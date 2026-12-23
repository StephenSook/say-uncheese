"""Compare each Rust print with the live Pillow renderer at its exact text bounds."""

import hashlib
import json
import subprocess
import sys
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image, ImageChops, ImageDraw

from services.renderer_py import render

from .fixtures import ITEMS, RECIPES

CRATE = Path(__file__).resolve().parents[2] / "crates/card-core"


def build_card():
    # Never fetch here: the Python job fetches every tracked crate before its tests.
    subprocess.run(
        ["cargo", "build", "--locked", "--offline", "--release", "--bin", "card"],
        cwd=CRATE,
        check=True,
    )
    return CRATE / "target/release/card"


@pytest.fixture(scope="module")
def card():
    return build_card()


def run(card, *args, code=0):
    cmd = subprocess.run([card, *args], text=True, capture_output=True)
    assert cmd.returncode == code, cmd
    assert len((cmd.stdout + cmd.stderr).splitlines()) == 1
    return cmd.stdout.strip()


@pytest.mark.parametrize("name", ITEMS)
def test_pillow_pixels(name, card, tmp_path, monkeypatch):
    path = RECIPES / f"{name}.json"
    out = tmp_path / "image.png"
    digest = run(card, "render", "--recipe", path, "--out", out)
    actual = Image.open(out)
    assert actual.format == "PNG"
    assert actual.mode == "RGB" and not actual.info
    assert digest == hashlib.sha256(actual.tobytes()).hexdigest()
    out.write_bytes(b"keep")
    run(card, "render", "--recipe", path, "--out", out, code=2)
    assert out.read_bytes() == b"keep"
    boxes = []
    original = ImageDraw.ImageDraw.text

    def measure(draw, xy, text, *args, **kwargs):
        boxes.append(draw.textbbox(xy, text, font=kwargs["font"], anchor=kwargs["anchor"]))
        return original(draw, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", measure)
    expected = Image.open(BytesIO(render.render(render.read_json(path))))
    assert actual.size == expected.size
    (box,) = boxes
    diff = ImageChops.difference(actual, expected)

    # Reject a missing or misplaced greeting even within the measured box.
    def ink(image):
        crop = image.crop(box)
        bg = Image.new("RGB", crop.size, crop.getpixel((0, 0)))
        return ImageChops.difference(crop, bg).convert("L").point(lambda x: 255 if x > 30 else 0)

    a, b = ink(actual), ink(expected)
    shared = ImageChops.darker(a, b).histogram()[255]
    union = ImageChops.lighter(a, b).histogram()[255]
    assert shared > 0.60 * union
    assert actual.crop(box).getextrema() == expected.crop(box).getextrema()
    diff.paste((0, 0, 0), box)
    outside = sum(n for n, color in diff.getcolors(1 << 20) if color != (0, 0, 0))
    print(f"{name} outside={outside} box={box} diff_bounds={diff.getbbox()}")
    # Pillow builds differ on the leftmost tree. Require the exact ARM
    # golden after substituting only the measured greeting. A different
    # pixel anywhere else fails, even when the difference count is equal.
    golden = json.loads(Path(__file__).with_name("golden.json").read_text())[name]["rgb_sha256"]
    actual.paste(expected.crop(box), box)
    assert hashlib.sha256(actual.tobytes()).hexdigest() == golden["darwin-arm64"]
    if name == "globe" and hashlib.sha256(expected.tobytes()).hexdigest() == golden["linux-x86_64"]:
        assert outside == 6
    else:
        assert outside == 0


def test_cli(card, tmp_path):
    path = RECIPES / "tag.json"
    out = tmp_path / "candidate.png"
    run(card, "render", "--recipe", path, "--out", out)
    args = ["verify", "--recipe", path, "--candidate", out]
    assert run(card, *args) == "release"
    image = Image.open(out)
    image.putpixel((0, 0), (1, 2, 3))
    image.save(out)
    assert run(card, *args, code=1) == "pixels"
    with out.open("ab") as candidate:
        candidate.truncate(16 * 1024 * 1024 + 1)  # png::MAX_FILE + 1
    assert run(card, *args, code=1) == "container:signature-or-size"
    run(card, "verify", code=2)
    bad = tmp_path / "bad.json"
    bad.write_text("{}", encoding="utf-8")
    run(card, "render", "--recipe", bad, "--out", out, code=1)
    recipe = render.read_json(path)
    recipe["greeting"] = "W" * 48
    recipe["layout"]["text_size"] = 80
    bad.write_text(json.dumps(recipe), encoding="utf-8")
    long_tag = tmp_path / "long.png"
    run(card, "render", "--recipe", bad, "--out", long_tag)
    diff = ImageChops.difference(Image.open(long_tag), image)
    diff.putpixel((0, 0), (0, 0, 0))
    left, _, right, _ = diff.getbbox()
    assert 31 <= left < right <= 719


def test_vectors_current(card):
    script = CRATE.parents[1] / "scripts/card_vectors.py"
    subprocess.run([sys.executable, "-B", script, "--check"], check=True)
