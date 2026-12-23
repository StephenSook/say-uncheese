"""The server releases the exact file the visitor's browser accepts in "Check this card"."""

import base64
import json
import subprocess
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image

from services.renderer_py.card_core import render_core
from services.renderer_py.render import SIZES, encode

ROOT = Path(__file__).resolve().parents[2]
WASM = ROOT / "web/public/card-core.wasm"
RECIPES = ROOT / "services/renderer_py/recipes"

# The browser's check, run in Node with the same module file the page fetches.
CHECK = """
import { readFileSync } from "node:fs";
const { wasm, recipe, png } = JSON.parse(readFileSync(0, "utf8"));
const { instance } = await WebAssembly.instantiate(readFileSync(wasm));
const core = instance.exports;
function put(bytes) {
  const at = core.card_alloc(bytes.length);
  new Uint8Array(core.memory.buffer, at, bytes.length).set(bytes);
  return at;
}
const text = new TextEncoder().encode(JSON.stringify(recipe));
const file = Buffer.from(png, "base64");
const a = put(text), b = put(file);
process.stdout.write(String(core.card_check(a, text.length, b, file.length)));
"""


def browser_check(recipe: dict, png: bytes) -> int:
    payload = {"wasm": str(WASM), "recipe": recipe, "png": base64.b64encode(png).decode()}
    result = subprocess.run(
        ["node", "--input-type=module", "-e", CHECK],
        input=json.dumps(payload).encode(),
        capture_output=True,
        check=True,
        timeout=30,
    )
    return int(result.stdout)


@pytest.mark.parametrize("change", [{"greeting": "!"}, {"assets": {"photo": "a" * 64}}])
def test_refuse_recipe_before_node(change):
    recipe = json.loads((RECIPES / "foil.json").read_text())
    with patch.object(subprocess, "run") as run:
        with pytest.raises(ValueError, match="approved clean recipe"):
            render_core(recipe | change)
        run.assert_not_called()


@pytest.mark.parametrize("defect", ["format", "mode", "size"])
def test_refuse_invalid_node_output(defect):
    recipe = json.loads((RECIPES / "foil.json").read_text())
    size = SIZES[recipe["template"]]
    out = BytesIO()
    image = Image.new("RGBA" if defect == "mode" else "RGB", (1, 1) if defect == "size" else size)
    image.save(out, "JPEG" if defect == "format" else "PNG")
    with patch.object(subprocess, "run") as run:
        run.return_value.stdout = out.getvalue()
        with pytest.raises(ValueError, match="Unexpected clean card"):
            render_core(recipe)
        assert json.loads(run.call_args.kwargs["input"]) == recipe


@pytest.mark.parametrize("name", ["globe", "foil", "post"])
def test_the_released_file_is_the_one_the_browser_accepts(name):
    recipe = json.loads((RECIPES / f"{name}.json").read_text())
    released = render_core(recipe)
    assert browser_check(recipe, released) == 1
    with Image.open(BytesIO(released)) as image:
        assert image.size == SIZES[recipe["template"]]
        saved_again = encode(image.convert("RGB"))
    # Same pixels in another file: not what the server released, so it differs.
    assert saved_again != released
    assert browser_check(recipe, saved_again) == 0
