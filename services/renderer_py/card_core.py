"""Draw workshop replacements with the same clean renderer as the browser.

The bytes returned are card-core's own PNG file, released unchanged, so "Check this card" can
compare the whole file and a released card has no room for anything but the clean drawing.
"""

import json
import subprocess
from io import BytesIO
from pathlib import Path

from PIL import Image

from .greetings import is_approved
from .render import SIZES

_SIGNATURE = b"\x89PNG\r\n\x1a\n"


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
    png = result.stdout
    if not png.startswith(_SIGNATURE):
        raise ValueError("Unexpected clean card file")
    with Image.open(BytesIO(png), formats=("PNG",)) as image:
        if image.mode != "RGB" or image.size != SIZES[recipe["template"]]:
            raise ValueError("Unexpected clean card size")
    return png
