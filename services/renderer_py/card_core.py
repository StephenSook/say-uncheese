"""Draw workshop replacements with the same clean renderer as the browser."""

import json
import struct
import subprocess
from pathlib import Path

from PIL import Image

from .greetings import is_approved
from .render import SIZES, encode


def render_core(recipe: dict) -> bytes:
    if not is_approved(recipe) or recipe["assets"]:
        raise ValueError("Expected an approved clean recipe")
    result = subprocess.run(
        ["node", Path(__file__).with_name("card_core.mjs")],
        input=json.dumps(recipe).encode(),
        stdout=subprocess.PIPE,
        check=True,
        timeout=10,
    )
    size = SIZES[recipe["template"]]
    if (
        len(result.stdout) != 8 + 4 * size[0] * size[1]
        or struct.unpack_from("<II", result.stdout) != size
    ):
        raise ValueError("Unexpected clean card size")
    return encode(Image.frombytes("RGB", size, result.stdout[8:], "raw", "RGBX"))
