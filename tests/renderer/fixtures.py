"""Generated test pictures. Neither picture needs the renderer to encode it."""

from io import BytesIO
from pathlib import Path
from random import Random

from PIL import Image, ImageDraw

RECIPES = Path(__file__).resolve().parents[2] / "services" / "renderer_py" / "recipes"
CARDS = ("globe", "foil", "post")
ITEMS = (*CARDS, "envelope", "tag")


def png(image):
    data = BytesIO()
    image.save(data, "PNG")
    return data.getvalue()


def snowman():
    image = Image.new("RGB", (576, 576), "#427fb4")
    draw = ImageDraw.Draw(image)
    rng = Random(21)
    for _ in range(180):
        x, y = rng.randrange(576), rng.randrange(576)
        draw.ellipse((x, y, x + 4, y + 4), "#def5fc")
    ink = "#152a46"
    draw.ellipse((58, 367, 520, 778), "#d4eef7", ink, 6)
    draw.ellipse((117, 93, 459, 438), "#fff9e9", ink, 7)
    draw.rounded_rectangle((137, 401, 427, 467), 31, "#c83145", ink, 6)
    draw.polygon([(169, 129), (191, 23), (378, 33), (397, 141)], ink)
    draw.line((120, 125, 444, 147), ink, 27)
    for x in (217, 343):
        draw.ellipse((x - 18, 210, x + 14, 248), ink)
    draw.polygon([(273, 259), (416, 308), (265, 304)], "#f67916", ink, 4)
    draw.arc((196, 273, 370, 371), 14, 166, ink, 11)
    return png(image)


def stripes():
    image = Image.new("RGB", (800, 600), "#76318c")
    draw = ImageDraw.Draw(image)
    for x in range(-600, 800, 64):
        draw.line((x, 0, x + 600, 600), "#eead48", 24)
    return png(image)
