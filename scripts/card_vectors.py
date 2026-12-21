"""Refresh recipe decisions with the Python validator and hashes with the Rust CLI."""

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from io import BytesIO
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from services.renderer_py import render  # noqa: E402
from tests.renderer.fixtures import snowman, stripes  # noqa: E402

CRATE = ROOT / "crates/card-core"
VECTORS = CRATE / "tests/vectors/cases.json"


def cases():
    for template in render.TEMPLATES:
        recipe = render.approved_recipe(template)
        yield f"bundle-{template}", recipe
        for source in (snowman, stripes):
            # Only the digest syntax is under test. Use fixture pixels as the
            # input so platform-specific PNG compression cannot change a case.
            with Image.open(BytesIO(source())) as image:
                digest = render.digest(image.tobytes())
            yield (
                f"{template}-{source.__name__}",
                {
                    **recipe,
                    "assets": {"photo": digest},
                },
            )

    tag = render.approved_recipe("tag-v1")
    yield "long-tag", {**tag, "greeting": "W" * 48, "layout": {"offset": 0, "text_size": 80}}
    base = render.approved_recipe("globe-v1")
    yield "extra-field", {**base, "derived_color": "red"}
    yield "missing-field", {k: v for k, v in base.items() if k != "assets"}
    yield "empty", {}
    yield "list", []
    yield "positional", list(base.values())
    for i, template in enumerate(("../x", "globe-v1/../..", "/x", "globe", None)):
        yield f"template-{i}", {**base, "template": template}
    yield "unknown-fallback", {**base, "fallback": "other"}
    for i, text in enumerate(
        (
            "A new greeting",
            "Unapproved text",
            "W" * 48,
            " ~",
            "A",
            "",
            "  ",
            "a\n",
            "\t",
            "\x1f",
            "\x7f",
            "\u00e9",
            "W" * 49,
            None,
            3,
        )
    ):
        yield f"greeting-{i}", {**base, "greeting": text}
    for i, layout in enumerate((None, {}, [0, 60], {"offset": 0}, {**base["layout"], "other": 1})):
        yield f"layout-{i}", {**base, "layout": layout}
    for key, low, high in (("offset", -40, 40), ("text_size", 40, 80)):
        for i, value in enumerate((low, high, low - 1, high + 1, True, float(low), str(low), None)):
            yield f"{key}-{i}", {**base, "layout": {**base["layout"], key: value}}
    for i, assets in enumerate((None, [], {"other": 1}, {"photo": "a" * 64, "extra": 0})):
        yield f"assets-{i}", {**base, "assets": assets}
    for i, photo in enumerate((None, 42, "A" * 64, "x" * 64, "0" * 63, "0" * 65, "a" * 64 + "\n")):
        yield f"photo-{i}", {**base, "assets": {"photo": photo}}


def inputs():
    for name, recipe in cases():
        yield {"name": name, "recipe": recipe}
    recipe = render.approved_recipe("globe-v1")
    raw = json.dumps(recipe)
    for name, old, new in (
        ("duplicate", '"greeting":', '"greeting": "a", "greeting":'),
        ("duplicate-layout", '"offset": 0', '"offset": 1, "offset": 0'),
        ("duplicate-assets", "{}", '{"photo": "' + "a" * 64 + '", "photo": "' + "b" * 64 + '"}'),
        ("negative-zero", '"offset": 0', '"offset": -0'),
    ):
        assert raw.count(old) == 1
        modified = raw.replace(old, new)
        yield {"name": name, "recipe": json.loads(modified), "raw": modified}


def generate():
    subprocess.run(
        ["cargo", "build", "--locked", "--offline", "--release", "--bin", "card"],
        cwd=CRATE,
        check=True,
    )
    vectors = []
    with tempfile.TemporaryDirectory(dir=CRATE / "target") as tmp:
        path = Path(tmp) / "recipe.json"
        for case in inputs():
            path.write_text(case.get("raw", json.dumps(case["recipe"])), encoding="utf-8")
            try:
                recipe = render.read_json(path)
                render.validate(recipe)
            except ValueError:
                case["valid"] = False
            else:
                case["valid"] = True
                if not recipe["assets"]:
                    out = Path(tmp) / (case["name"] + ".png")
                    cmd = [CRATE / "target/release/card", "render", "--recipe", path, "--out", out]
                    digest = subprocess.check_output(cmd, text=True).strip()
                    with Image.open(out) as image:
                        assert (
                            image.mode == "RGB" and image.size == render.SIZES[recipe["template"]]
                        )
                        assert hashlib.sha256(image.tobytes()).hexdigest() == digest
                    case["sha256"] = digest
            vectors.append(case)
    return vectors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true", help="rewrite the pinned vectors")
    mode.add_argument("--check", action="store_true", help="fail if the vectors are stale")
    args = parser.parse_args()
    vectors = generate()
    data = (json.dumps(vectors, indent=2, sort_keys=True) + "\n").encode()
    if args.check:
        if not VECTORS.is_file() or VECTORS.read_bytes() != data:
            raise SystemExit("stale card vectors")
    else:
        VECTORS.write_bytes(data)
    print(
        f"{len(vectors)} vectors, {sum(v['valid'] for v in vectors)} valid, "
        f"{sum('sha256' in v for v in vectors)} clean hashes"
    )


if __name__ == "__main__":
    main()
