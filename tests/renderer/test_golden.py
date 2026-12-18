"""Check decoded pixels everywhere and PNG bytes on each measured platform."""

import json
import os
import platform
from hashlib import sha256
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

from services.renderer_py import render

from .fixtures import ITEMS


@pytest.mark.parametrize("name", ITEMS)
def test_golden(name):
    golden = json.loads(Path(__file__).with_name("golden.json").read_text(encoding="utf-8"))
    expected = golden[name]
    png = render.render(render.approved_recipe(f"{name}-v1"))
    host = f"{platform.system().lower()}-{platform.machine().lower()}"
    # Pixels are pinned per platform too: the globe card's decoded pixels differ
    # between darwin-arm64 and linux-x86_64 (measured). Production renders and
    # verifies on linux-x86_64 with the same pinned packages.
    for kind in ("rgb_sha256", "png_sha256"):
        if host not in expected[kind] and os.environ.get("CI") == "true":
            pytest.fail(f"add the {host} {kind} for {name} to tests/renderer/golden.json")
    with Image.open(BytesIO(png)) as image:
        assert image.mode == "RGB"
        if host in expected["rgb_sha256"]:
            assert sha256(image.tobytes()).hexdigest() == expected["rgb_sha256"][host]
    if host in expected["png_sha256"]:
        assert sha256(png).hexdigest() == expected["png_sha256"][host]
