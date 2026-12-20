"""Original paper-cut illustrations. All measurements are in canvas pixels."""

import math
from random import Random

from PIL import Image, ImageDraw, ImageFont, ImageOps

PAPER = "#fff4d9"
GOLD = "#efbf6b"
INK = "#102b42"
RED = "#d54236"
PINE = "#105355"
ICE = "#a3ded5"


def dot(d, x, y, r, color):
    d.ellipse((x - r, y - r, x + r, y + r), fill=color)


def star(d, x, y, r, color, points=4):
    verts = []
    for i in range(2 * points):
        a = i * math.pi / points
        length = r * (0.26 if i % 2 else 1)
        verts.append((x + length * math.sin(a), y - length * math.cos(a)))
    d.polygon(verts, color)


def sky(d, box, seed, color, count):
    x, y, w, h = box
    rng = Random(seed)
    for _ in range(count):
        dot(d, rng.randrange(x, x + w), rng.randrange(y, y + h), rng.randrange(2, 6), color)
    for _ in range(count // 9):
        star(d, rng.randrange(x, x + w), rng.randrange(y, y + h), rng.randrange(12, 32), color)


def tree(d, x, y, h, color, snow=False):
    d.rectangle((x - h * 0.026, y - h * 0.28, x + h * 0.026, y), color)
    for i in (2, 1, 0):
        w = h * (0.14 + i * 0.058)
        top = y - h + i * h * 0.208
        bottom = top + h * 0.448
        d.polygon([(x - w, bottom), (x, top), (x + w, bottom)], color)
        if snow:
            d.polygon(
                [
                    (x, top),
                    (x - w * 0.78, bottom - h * 0.09),
                    (x, bottom - h * 0.20),
                    (x + w * 0.7, bottom - h * 0.12),
                ],
                PAPER,
            )


def illustration(kind):
    """Draw a square print. The arch and the landscape use its central region."""
    colors = {"village": "#295774", "fir": "#072f35", "alpine": "#f8b895"}
    im = Image.new("RGB", (1200, 1200), colors[kind])
    d = ImageDraw.Draw(im)
    sky(d, (0, 0, 1200, 1050), 41, PAPER, 180)
    if kind == "alpine":
        dot(d, 798, 415, 143, RED)
        for x, y, w, c in [
            (840, 443, 440, "#4c8390"),
            (330, 336, 550, "#286478"),
            (625, 523, 395, INK),
        ]:
            d.polygon([(x - w, 940), (x, y), (x + w, 940)], c)
            d.polygon([(x, y), (x + w, 940), (x + 48, 940)], "#76b7b3")
            d.polygon(
                [
                    (x, y),
                    (x + w * 0.36, y + 0.36 * (940 - y)),
                    (x + 32, y + 82),
                    (x, y + 150),
                    (x - 26, y + 94),
                    (x - w * 0.32, y + 0.32 * (940 - y)),
                ],
                PAPER,
            )
    else:
        if kind == "village":
            dot(d, 815, 318, 141, GOLD)
            dot(d, 755, 270, 130, colors[kind])
        d.ellipse((-500, 605, 1350, 1450), "#498a94")
        d.ellipse((160, 548, 1740, 1450), "#397481")
    for x in range(0, 1250, 44):
        tree(d, x, 858, 155 + (x * 13) % 117, PINE)
    d.ellipse((-520, 757, 1520, 1500), ICE)
    d.ellipse((135, 810, 2010, 1530), PAPER)
    if kind == "village":
        for x, y, h in [(255, 843, 490), (920, 830, 370), (115, 888, 312)]:
            tree(d, x, y, h, INK, True)
        for i in range(18):
            dot(d, 679 - i * 9 + 25 * math.sin(i * 0.4), 514 - 13 * i, 8 + i * 0.55, ICE)
        d.rectangle((650, 498, 707, 619), "#9b2931")
        d.rectangle((643, 488, 714, 510), PAPER)
        d.rectangle((395, 642, 793, 859), RED)
        d.polygon([(373, 651), (518, 488), (674, 651)], RED)
        d.polygon([(516, 489), (711, 489), (836, 652), (664, 652)], ICE)
        d.line([(361, 657), (514, 480), (712, 480), (838, 651)], PAPER, 29, joint="curve")
        d.line([(514, 480), (666, 657)], PAPER, 23)
        d.rectangle((467, 704, 566, 860), "#82283b")
        dot(d, 516, 615, 35, GOLD)
        dot(d, 544, 790, 6, GOLD)
        for x in (618, 712):
            d.rectangle((x, 702, x + 55, 776), GOLD)
            d.line((x + 28, 702, x + 28, 776), RED, 6)
            d.line((x, 740, x + 55, 740), RED, 6)
        tree(d, 925, 920, 260, PINE, True)
    elif kind == "fir":
        d.ellipse((234, 904, 966, 988), "#669699")
        d.rectangle((561, 716, 639, 946), "#794441")
        for i in range(4):
            w = 334 - i * 60
            top = 495 - i * 86
            bottom = 881 - i * 122
            d.polygon([(600, top), (600 - w, bottom), (600 + w, bottom)], "#0b5953")
            d.polygon([(600, top), (600 - w, bottom), (600, bottom)], "#148475")
            d.arc((600 - w, top + 35, 600 + w, bottom - 29), 28, 152, GOLD, 7)
            for j in range(7 - i):
                a = math.radians(33 + 114 * j / (6 - i))
                dot(
                    d,
                    600 + w * math.cos(a),
                    (top + bottom) / 2 + (bottom - top - 64) / 2 * math.sin(a),
                    16,
                    [RED, PAPER, GOLD][(i + j) % 3],
                )
        star(d, 600, 224, 93, GOLD, 5)
    else:
        for x, h in [(78, 460), (208, 310), (1060, 293), (1160, 397)]:
            tree(d, x, 902, h, INK)
    d.ellipse((-553, 958, 1270, 1615), "#e9f9eb")
    for x, y, r in [(366, 377, 28), (936, 479, 39), (513, 278, 20)]:
        star(d, x, y, r, PAPER)
    return im


def window(im, recipe, photo, box, shape):
    x, y, right, bottom = box
    w, h = right - x, bottom - y
    source = photo if photo is not None else illustration(recipe["fallback"])
    filling = ImageOps.fit(source, (w, h), method=Image.Resampling.LANCZOS)
    mask = Image.new("L", (w, h))
    d = ImageDraw.Draw(mask)
    if shape == "circle":
        d.ellipse((0, 0, w - 1, h - 1), 255)
    elif shape == "arch":
        d.ellipse((0, 0, w - 1, w - 1), 255)
        d.rectangle((0, w // 2, w - 1, h - 1), 255)
    else:
        d.rectangle((0, 0, w - 1, h - 1), 255)
    im.paste(filling, (x, y), mask)


def title(d, text, y, height, color, thickness):
    # Geometric display lettering built from arcs and straight strokes.
    h = height
    w = int(0.80 * h)
    gap = int(h * 0.30)
    left = 750 - (len(text) * (w + gap) - gap) // 2
    for i, letter in enumerate(text):
        x = left + i * (w + gap)
        t = thickness

        def stroke(*points, x=x, t=t):
            path = [(x + int(a * w), y + int(b * h)) for a, b in points]
            d.line(path, color, t, joint="curve")

        if letter == "O":
            d.ellipse(
                (x - t // 2, y - t // 2, x + w + t // 2, y + h + t // 2), outline=color, width=t
            )
        elif letter == "J":
            stroke((0.25, 0), (1.12, 0))
            stroke((1, 0), (1, 0.62))
            d.arc(
                (x - t // 2, y + int(0.22 * h) - t // 2, x + w + t // 2, y + h + t // 2),
                0,
                180,
                color,
                t,
            )
        elif letter == "Y":
            stroke((0, 0), (0.5, 0.53), (1, 0))
            stroke((0.5, 0.49), (0.5, 1.08))
        elif letter == "N":
            stroke((0, 1.04), (0, -0.04), (1, 1.04), (1, -0.04))
        elif letter in "EL":
            stroke((0, -t / (2 * h)), (0, 1 + t / (2 * h)))
            stroke((0, 1), (1, 1))
            if letter == "E":
                stroke((0, 0), (1, 0))
                stroke((0, 0.5), (0.83, 0.5))
        elif letter == "P":
            stroke((0, 1.06), (0, -t / (2 * h)))
            stroke((0, 0), (0.62, 0))
            d.arc(
                (x + int(w * 0.2) - t // 2, y - t // 2, x + w + t // 2, y + int(0.55 * h) + t // 2),
                -90,
                90,
                color,
                t,
            )
            stroke((0, 0.55), (0.62, 0.55))
        elif letter == "A":
            stroke((0, 1.04), (0.5, -0.02), (1, 1.04))
            stroke((0.17, 0.71), (0.83, 0.71))
        elif letter == "C":
            d.arc((x - t // 2, y - t // 2, x + w + t // 2, y + h + t // 2), 40, 320, color, t)


def greeting(d, recipe, y, color, *, x=750, width=None):
    text = recipe["greeting"]
    size = recipe["layout"]["text_size"]
    font = ImageFont.load_default(size=size)
    if width is not None:
        while size > 1:
            left, _, right, _ = d.textbbox((0, 0), text, font=font, anchor="mm")
            if max(-left, right) <= width // 2:
                break
            size -= 1
            font = ImageFont.load_default(size=size)
    elif font.getlength(text) > 1210:
        font = ImageFont.load_default(size=int(size * 1200 / font.getlength(text)))
    d.text((x, y), text, font=font, fill=color, anchor="mm")


def globe(im, d, recipe, photo, shift):
    im.paste(INK, (0, 0, *im.size))
    sky(d, (50, 74, 1400, 1483), 7, ICE, 158)
    y = 1060 + shift
    for r, c in [(598, ICE), (591, "#205267"), (557, PAPER)]:
        dot(d, 750, y, r, c)
    window(im, recipe, photo, (202, y - 548, 1298, y + 548), "circle")
    d.arc((175, y - 575, 1325, y + 575), 203, 252, PAPER, 13)
    for x, dy, r in [(237, -300, 65), (1310, 130, 54), (176, 160, 28), (1210, -435, 39)]:
        star(d, x, y + dy, r, GOLD)
    for x, h in [(44, 421), (148, 275), (282, 176), (1218, 176), (1352, 275), (1456, 421)]:
        tree(d, x, y + 650, h, "#26727b", True)
    d.ellipse((-470, y + 581, 1970, y + 1230), ICE)
    d.rectangle((0, y + 685, 1500, 2100), ICE)
    d.ellipse((243, y + 628, 1257, y + 712), "#60a8ac")
    d.polygon([(411, y + 470), (1089, y + 470), (1178, y + 652), (322, y + 652)], "#a53232")
    d.rounded_rectangle((384, y + 464, 1116, y + 505), 20, GOLD)
    d.rounded_rectangle((303, y + 624, 1197, y + 668), 22, RED)
    for i in range(-4, 5):
        star(d, 750 + 74 * i, y + 565, 31 if i % 2 == 0 else 14, PAPER)
    title(d, "JOY", 129, 224, PAPER, 47)
    for x in (267, 1233):
        star(d, x, 247, 61, GOLD)
    greeting(d, recipe, 1884, INK)
    for x in (685, 750, 815):
        star(d, x, 2001, 22 if x == 750 else 10, INK)


def foil(im, d, recipe, photo, shift):
    wine = "#59172b"
    im.paste(wine, (0, 0, *im.size))
    for pad, line in [(52, 7), (77, 2)]:
        d.rectangle((pad, pad, 1500 - pad, 2100 - pad), outline=GOLD, width=line)
    y = 210 + shift
    for r in range(620, 493, -18):
        color = GOLD if r in (620, 494) else "#b87a52"
        d.arc((750 - r, y + 490 - r, 750 + r, y + 490 + r), 180, 360, color, 4)
        for x in (750 - r, 750 + r):
            d.line((x, y + 490, x, y + 1190), color, 4)
    for side in (-1, 1):
        for i in range(6):
            x = 750 + side * (578 - 55 * i)
            star(d, x, 169 + 14 * (5 - i) ** 2, 38 - i * 4, GOLD)
    window(im, recipe, photo, (260, y, 1240, y + 1180), "arch")
    for i in range(3):
        d.line((130, y + 1182 + i * 14, 1370, y + 1182 + i * 14), GOLD, 4)
    for x in (194, 1306):
        for cy in range(y + 560, y + 1160, 98):
            star(d, x, cy, 36, GOLD)
    title(d, "NOEL", 1550, 181, GOLD, 24)
    for x in (734, 800):
        dot(d, x + 95, 1496, 12, GOLD)
    greeting(d, recipe, 1890, PAPER)


def post(im, d, recipe, photo, shift):
    im.paste(PAPER, (0, 0, *im.size))
    for side in (0, 1):
        for i in range(21):
            x, y = 70 + 68 * i, 43 + 2014 * side
            d.line((x - 17, y + 15, x + 10, y - 15), [RED, PINE][i % 2], 22)
        for i in range(28):
            x, y = 43 + 1414 * side, 130 + 68 * i
            d.line((x - 15, y - 12, x + 15, y + 15), [PINE, RED][i % 2], 22)
    title(d, "PEACE", 207, 204, RED, 37)
    y = 568 + shift
    d.rectangle((105, y - 14, 1395, y + 924), PINE)
    window(im, recipe, photo, (119, y, 1381, y + 910), "rect")
    # A steam train travels along the lower edge of the print.
    base = y + 1040
    for i in range(13):
        dot(d, 1228 - i * 28, base - 188 - i * 10, 13 + i * 2, "#cee8df")
    d.rectangle((105, base - 109, 1395, base + 12), ICE)
    d.line((105, base, 1395, base), INK, 13)
    for x in (184, 455, 726):
        d.rectangle((x, base - 119, x + 240, base - 31), RED)
        d.rectangle((x - 10, base - 133, x + 250, base - 114), INK)
        for j in range(5):
            d.rectangle((x + 17 + j * 44, base - 99, x + 47 + j * 44, base - 60), GOLD)
        for wx in (x + 46, x + 194):
            dot(d, wx, base - 22, 22, INK)
            dot(d, wx, base - 22, 9, PAPER)
    d.rectangle((997, base - 173, 1118, base - 38), PINE)
    d.rectangle((982, base - 189, 1133, base - 170), INK)
    d.rectangle((1015, base - 149, 1098, base - 96), GOLD)
    d.rectangle((1118, base - 113, 1282, base - 33), RED)
    d.polygon([(1212, base - 97), (1192, base - 171), (1265, base - 171), (1245, base - 97)], INK)
    for x in (1046, 1140, 1234):
        dot(d, x, base - 41, 41, INK)
        dot(d, x, base - 41, 28, RED)
    d.line((1046, base - 41, 1234, base - 41), PAPER, 9)
    greeting(d, recipe, 1820, PINE)
    for i in range(-2, 3):
        star(d, 750 + i * 74, 1951, 26 if i % 2 == 0 else 12, RED)


def envelope(im, d, recipe, photo, shift):
    im.paste(PAPER, (0, 0, *im.size))
    for i in range(21):
        x = 60 + 69 * i
        for y in (37, 1012):
            d.line((x - 14, y + 14, x + 14, y - 14), [PINE, RED][i % 2], 20)
    # A miniature winter scene doubles as the stamp.
    d.rectangle((1190, 95, 1400, 305), outline=RED, width=5)
    im.paste(illustration(recipe["fallback"]).resize((180, 180)), (1205, 110))
    for y in (175, 195, 215):
        d.arc((1060, y, 1270, y + 72), 180, 360, INK, 4)
    greeting(d, recipe, 245 + shift, PINE)
    for y in (480, 625, 770):
        d.line((315, y, 1185, y), "#be9470", 3)
    for x, h in ((80, 230), (188, 320), (1312, 320), (1420, 230)):
        tree(d, x, 938, h, PINE, True)
    star(d, 750, 904, 46, RED)


def tag(im, d, recipe, photo, shift):
    im.paste(PINE, (0, 0, *im.size))
    d.rounded_rectangle((26, 26, 723, 1023), 48, outline=GOLD, width=5)
    dot(d, 375, 96, 36, GOLD)
    dot(d, 375, 96, 23, PAPER)
    y = 411 + shift
    dot(d, 375, y, 235, GOLD)
    window(im, recipe, None, (147, y - 228, 603, y + 228), "circle")
    for x in (98, 652):
        star(d, x, y, 35, GOLD)
    greeting(d, recipe, 747, PAPER, x=375, width=688)
    d.line((119, 909, 631, 909), PAPER, 3)


def draw(im, recipe, photo):
    painters = {
        "globe-v1": globe,
        "foil-v1": foil,
        "post-v1": post,
        "envelope-v1": envelope,
        "tag-v1": tag,
    }
    painters[recipe["template"]](im, ImageDraw.Draw(im), recipe, photo, recipe["layout"]["offset"])
