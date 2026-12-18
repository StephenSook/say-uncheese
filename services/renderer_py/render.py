"""Build a card from a versioned recipe and content-addressed bytes."""

import argparse
import hashlib
import json
import re
import sys
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageOps

from . import artwork

SIZE = (1500, 2100)
CARDS = ("globe-v1", "foil-v1", "post-v1")
SIZES = {**dict.fromkeys(CARDS, SIZE), "envelope-v1": (1500, 1050), "tag-v1": (750, 1050)}
TEMPLATES = tuple(SIZES)
RECIPES = Path(__file__).with_name("recipes")
FALLBACKS = ("village", "fir", "alpine")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_json(path):
    return _parse_json(Path(path).read_text(encoding="utf-8"))


def _parse_json(text):
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("duplicate JSON field")
        return obj

    return json.loads(text, object_pairs_hook=unique)


def validate(recipe):
    if type(recipe) is not dict or set(recipe) != {
        "template",
        "greeting",
        "layout",
        "fallback",
        "assets",
    }:
        raise ValueError("invalid recipe fields")
    if recipe["template"] not in TEMPLATES or recipe["fallback"] not in FALLBACKS:
        raise ValueError("unknown template or fallback")
    greeting = recipe["greeting"]
    if (
        not isinstance(greeting, str)
        or not re.fullmatch(r"[ -~]{1,48}", greeting)
        or not greeting.strip()
    ):
        raise ValueError("use a short printable ASCII greeting")
    layout = recipe["layout"]
    if type(layout) is not dict or set(layout) != {"offset", "text_size"}:
        raise ValueError("invalid layout")
    for key, low, high in [("offset", -40, 40), ("text_size", 40, 80)]:
        if type(layout[key]) is not int or not low <= layout[key] <= high:
            raise ValueError(f"invalid {key}")
    assets = recipe["assets"]
    if type(assets) is not dict or set(assets) - {"photo"}:
        raise ValueError("unsupported asset")
    if assets and recipe["template"] not in CARDS:
        raise ValueError("this item cannot use a picture")
    if assets and not (
        isinstance(assets["photo"], str) and re.fullmatch("[0-9a-f]{64}", assets["photo"])
    ):
        raise ValueError("expected lowercase SHA-256")


def grant(clean, photo_sha256):
    """Attach a grant without changing the previously approved replacement."""
    validate(clean)
    if clean["assets"]:
        raise ValueError("expected a clean recipe")
    original = {**clean, "layout": clean["layout"].copy(), "assets": {"photo": photo_sha256}}
    validate(original)
    return original


def decode_photo(data):
    with Image.open(BytesIO(data), formats=("JPEG", "PNG")) as source:
        if source.width * source.height > 24_000_000:
            raise ValueError("photo too large")
        return ImageOps.exif_transpose(source).convert("RGB")


def encode(canvas):
    out = BytesIO()
    # Only pixels cross this boundary. Do not reuse a source image's info.
    Image.frombytes("RGB", canvas.size, canvas.tobytes()).save(out, format="PNG", compress_level=6)
    return out.getvalue()


def render(recipe: dict, assets: dict[str, bytes] | None = None) -> bytes:
    """Render only the exact inputs named by the recipe. Use the clean recipe to rebuild."""
    validate(recipe)
    assets = {} if assets is None else assets
    if set(assets) != set(recipe["assets"].values()):
        raise ValueError("missing or extra input")
    photo = None
    if recipe["assets"]:
        key = recipe["assets"]["photo"]
        if digest(assets[key]) != key:
            raise ValueError("wrong asset bytes")
        photo = decode_photo(assets[key])
    canvas = Image.new("RGB", SIZES[recipe["template"]])
    artwork.draw(canvas, recipe, photo)
    return encode(canvas)


def manifest(recipe, png):
    validate(recipe)
    return {"recipe": recipe, "png_sha256": digest(png)}


@dataclass(frozen=True)
class BundledRecipe:
    """Use the template and file digest as the cache key for the parsed recipe."""

    template: str
    sha256: str
    recipe: dict = field(compare=False)


def bundled_recipe(template):
    """Read only a bundled template. Never use an unchecked manifest path."""
    if template not in TEMPLATES:
        raise ValueError("unknown template")
    data = (RECIPES / (template.removesuffix("-v1") + ".json")).read_bytes()
    recipe = _parse_json(data.decode("utf-8"))
    validate(recipe)
    if recipe["template"] != template or recipe["assets"]:
        raise ValueError("invalid bundled recipe")
    return BundledRecipe(template, digest(data), recipe)


def approved_recipe(template):
    return bundled_recipe(template).recipe


def render_run(picture: bytes | None = None) -> dict[str, bytes]:
    """Make all cards and both picture-free items. Omit the picture after withdrawal."""
    outputs = {}
    for template in TEMPLATES:
        recipe = approved_recipe(template)
        assets = {}
        if template in CARDS and picture is not None:
            key = digest(picture)
            recipe = grant(recipe, key)
            assets[key] = picture
        outputs[template.removesuffix("-v1")] = render(recipe, assets)
    return outputs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--recipe", required=True, type=Path)
    parser.add_argument("--picture", required=True, help="picture file or none")
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    try:
        recipe = read_json(args.recipe)
        validate(recipe)
        assets = {}
        if args.picture != "none":
            if recipe["template"] not in CARDS:
                raise ValueError("this item cannot use a picture")
            data = Path(args.picture).read_bytes()
            key = digest(data)
            if not recipe["assets"]:
                recipe = grant(recipe, key)
            assets[key] = data
        png = render(recipe, assets)
        record = json.dumps(manifest(recipe, png), indent=2) + "\n"
        sidecar = args.out.with_suffix(".manifest.json")
        if sidecar.exists():
            raise ValueError("manifest already exists")
        with args.out.open("xb") as out, sidecar.open("x", encoding="utf-8") as meta:
            out.write(png)
            meta.write(record)
    except (OSError, ValueError, RecursionError, Image.DecompressionBombError) as exc:
        print(f"Cannot render: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
