"""A grant can change a window but cannot change the replacement."""

import json
import subprocess
import sys
from io import BytesIO

import pytest
from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps

from services.renderer_py import artwork
from services.renderer_py import render as cards

from .fixtures import CARDS, ITEMS, RECIPES, snowman, stripes


def center_pixels(image, x, y):
    return image.crop((x - 80, y - 80, x + 80, y + 80)).tobytes()


@pytest.mark.parametrize("name", CARDS)
def test_grant_and_rebuild(name, monkeypatch):
    path = RECIPES / f"{name}.json"
    approved = cards.read_json(path)
    baseline = cards.render(approved)
    originals, rebuilt = [], []
    for source in (snowman(), stripes()):
        key = cards.digest(source)
        grant = cards.grant(approved, key)
        initial = cards.render(grant, assets={key: source})
        assert initial == cards.render(grant, {key: source})
        assert initial != baseline
        with Image.open(BytesIO(initial)) as im:
            assert im.size == (1500, 2100) and im.mode == "RGB" and not im.info
            width, height, center = {
                "globe": (1096, 1096, 1060),
                "foil": (980, 1180, 800),
                "post": (1262, 910, 1023),
            }[name]
            patch = ImageOps.fit(
                cards.decode_photo(source), (width, height), method=Image.Resampling.LANCZOS
            )
            assert center_pixels(im, 750, center + approved["layout"]["offset"]) == center_pixels(
                patch, width // 2, height // 2
            )
        originals.append(initial)
        with monkeypatch.context() as guard:
            guard.setattr(cards, "decode_photo", lambda *_: pytest.fail("read during rebuild"))
            assert approved == cards.read_json(path)
            replacement = cards.render(approved, {})
            assert baseline == replacement
            rebuilt.append(replacement)
    assert originals[0] != originals[1]
    assert rebuilt[0] == rebuilt[1]


def test_picture_free_items_in_every_run():
    assert snowman() == snowman() != stripes()
    a, b, clean = cards.render_run(snowman()), cards.render_run(stripes()), cards.render_run()
    assert set(a) == set(b) == set(clean) == set(ITEMS)
    for name in CARDS:
        assert len({a[name], b[name], clean[name]}) == 3
    for name in ("envelope", "tag"):
        recipe = cards.read_json(RECIPES / f"{name}.json")
        assert a[name] == b[name] == clean[name] == cards.render(recipe, {})
        with Image.open(BytesIO(clean[name])) as im:
            assert im.mode == "RGB" and not im.info
            assert len(im.getcolors(maxcolors=100000) or []) > 2
        with pytest.raises(ValueError):
            cards.grant(recipe, cards.digest(snowman()))


def test_tag_greeting_matches_old_pixels_and_fits_long_text():
    recipe = cards.read_json(RECIPES / "tag.json")
    default = Image.open(BytesIO(cards.render(recipe)))
    # Redraw the greeting band with the original fixed size and anchor.
    old = default.copy()
    old.paste(artwork.PINE, (31, 680, 719, 830))
    ImageDraw.Draw(old).text(
        (375, 747),
        recipe["greeting"],
        font=ImageFont.load_default(size=recipe["layout"]["text_size"]),
        fill=artwork.PAPER,
        anchor="mm",
    )
    assert default.tobytes() == old.tobytes()

    recipe["greeting"] = "W" * 48
    recipe["layout"]["text_size"] = 80
    long_tag = Image.open(BytesIO(cards.render(recipe)))
    left, _, right, _ = ImageChops.difference(default, long_tag).getbbox()
    assert 31 <= left < right <= 719


def test_bad_inputs():
    recipe = cards.read_json(RECIPES / "globe.json")
    key = cards.digest(snowman())
    granted = cards.grant(recipe, key)
    for inputs in ({}, {key: stripes()}):
        with pytest.raises(ValueError):
            cards.render(granted, inputs)
    with pytest.raises(ValueError):
        cards.render(recipe, {key: snowman()})
    with pytest.raises(ValueError):
        cards.render({**recipe, "derived_color": "red"})


def test_separate_processes():
    script = """
import json, sys
from services.renderer_py import render
source = sys.stdin.buffer.read()
key = render.digest(source)
result = {}
for path in sys.argv[1:]:
    approved = render.read_json(path)
    original = render.render(render.grant(approved, key), {key: source})
    rebuilt = render.render(render.read_json(path))
    result[approved["template"]] = [render.digest(original), render.digest(rebuilt)]
print(json.dumps(result))
"""

    def workshop(data):
        paths = [RECIPES / f"{name}.json" for name in CARDS]
        run = subprocess.run(
            [sys.executable, "-B", "-c", script, *paths],
            input=data,
            capture_output=True,
            check=True,
        )
        return json.loads(run.stdout)

    a, b = workshop(snowman()), workshop(stripes())
    assert set(a) == set(b) == {f"{name}-v1" for name in CARDS}
    for template in a:
        assert a[template][0] != b[template][0]
        assert a[template][1] == b[template][1]
    print(f"separate processes: {len(a)} distinct original pairs, {len(a)} matching replacements")


@pytest.mark.parametrize("picture", [False, True])
def test_render_cli(tmp_path, picture):
    source = tmp_path / "drawing.png"
    if picture:
        source.write_bytes(snowman())
    png = tmp_path / "card.png"
    path = RECIPES / "globe.json"
    cmd = [
        sys.executable,
        "-B",
        "-m",
        "services.renderer_py.render",
        "--recipe",
        path,
        "--picture",
        source if picture else "none",
        "--out",
        png,
    ]
    subprocess.run(cmd, check=True)
    recipe = cards.read_json(path)
    assets = {}
    if picture:
        key = cards.digest(snowman())
        recipe = cards.grant(recipe, key)
        assets[key] = snowman()
    assert png.read_bytes() == cards.render(recipe, assets)
    manifest = png.with_suffix(".manifest.json")
    assert cards.read_json(manifest) == cards.manifest(recipe, png.read_bytes())
    png.unlink()
    manifest.unlink()
    for existing, missing in ((png, manifest), (manifest, png)):
        existing.write_bytes(b"keep")
        assert subprocess.run(cmd, capture_output=True).returncode == 1
        assert existing.read_bytes() == b"keep"
        assert not missing.exists()
        existing.unlink()
