"""Generate the app icons and link preview from the card wordmark, or check them."""

import argparse
import base64
import json
import sys
from pathlib import Path
from textwrap import indent

ROOT = Path(__file__).resolve().parents[1]
IOS = ROOT / "ios/SayUncheese"
CATALOG = IOS / "Assets.xcassets"
RES = ROOT / "android/app/src/main/res"
DESIGN = ROOT / "design/generated"
ANDROID = "http://schemas.android.com/apk/res/android"


def svg_art(layers):
    paths = ['  <g stroke-linecap="round" stroke-linejoin="round">']
    for path, fill, line, width in layers:
        paths.append(
            f'    <path fill="{fill or "none"}" stroke="{line}" stroke-width="{width}" d="{path}"/>'
        )
    return "\n".join([*paths, "  </g>"])


def square(art, paper, size):
    # Centre the envelope at (50, 49.5) with a narrow paper margin at favicon size.
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}"
     viewBox="6 5.5 88 88">
  <rect x="6" y="5.5" width="88" height="88" fill="{paper}"/>
{art}
</svg>
"""


def preview(art, paper, ink, display):
    # Keep the existing display face available when the SVG is opened on its own.
    font = (IOS / "Fonts/ProtestRiot-Regular.ttf").read_bytes()
    encoded = base64.b64encode(font).decode("ascii")
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="630"
     viewBox="0 0 1200 630">
  <style>
    @font-face {{
      font-family: "{display}";
      src: url("data:font/ttf;base64,{encoded}") format("truetype");
    }}
  </style>
  <rect width="1200" height="630" fill="{paper}"/>
  <g transform="translate(600 184) scale(4.2) translate(-50 -49.5)">
{indent(art, "  ")}
  </g>
  <g text-anchor="middle" fill="{ink}" font-family="{display}">
    <text x="600" y="440" font-size="106">Say Uncheese</text>
    <text x="600" y="552" font-size="52">I took my photo back from the Christmas card.</text>
  </g>
</svg>
"""


def vector(layers, *, monochrome):
    # Scale about the drawing centre, keeping the outer stroke inside a 33 dp radius.
    paths = []
    for index, (path, fill, line, width) in enumerate(layers):
        if monochrome:
            # Leave the envelope open and fill the star so it covers the flap lines.
            fill = line if index == len(layers) - 1 else None
        color = f' android:fillColor="{fill}"' if fill else ""
        paths.append(f"""        <path android:pathData="{path}"{color}
            android:strokeColor="{line}" android:strokeWidth="{width}"
            android:strokeLineCap="round" android:strokeLineJoin="round"/>""")
    drawing = "\n".join(paths)
    return f"""<vector xmlns:android="{ANDROID}"
    android:width="108dp" android:height="108dp"
    android:viewportWidth="108" android:viewportHeight="108">
    <group android:scaleX="0.62" android:scaleY="0.62"
        android:translateX="23" android:translateY="23.31">
{drawing}
    </group>
</vector>
"""


def outputs():
    wordmark = json.loads((ROOT / "design/cards.json").read_text())["art"]["wordmark"]
    tokens = json.loads((ROOT / "design/tokens.json").read_text())
    colors = {name: entry["hex"] for name, entry in tokens["palette"].items()}
    paper = colors["paper-eggnog"]
    outline = tokens["rules"]["outline"]
    layers = [
        (
            layer["path"],
            colors[layer["fill"]] if "fill" in layer else None,
            colors[layer["line"]],
            layer.get("width", outline["px"]),
        )
        for layer in wordmark
    ]
    if not layers:
        raise ValueError("empty wordmark")
    art = svg_art(layers)
    display = tokens["fonts"]["display"]["family"]
    info = {"author": "xcode", "version": 1}
    icon = {"filename": "icon.png", "idiom": "universal", "platform": "ios", "size": "1024x1024"}
    app_icon = {"images": [icon], "info": info}
    return {
        ROOT / "web/public/icon.svg": square(art, paper, 16),
        DESIGN / "icon-1024.svg": square(art, paper, 1024),
        DESIGN / "preview-1200x630.svg": preview(art, paper, colors[outline["color"]], display),
        CATALOG / "Contents.json": json.dumps({"info": info}, indent=2) + "\n",
        CATALOG / "AppIcon.appiconset/Contents.json": json.dumps(app_icon, indent=2) + "\n",
        RES / "values/colors.xml": f"""<resources>
    <color name="ic_launcher_background">{paper}</color>
</resources>
""",
        RES / "drawable/ic_launcher_foreground.xml": vector(layers, monochrome=False),
        RES / "drawable/ic_launcher_monochrome.xml": vector(layers, monochrome=True),
        RES / "mipmap-anydpi-v26/ic_launcher.xml": f"""<adaptive-icon xmlns:android="{ANDROID}">
    <background android:drawable="@color/ic_launcher_background"/>
    <foreground android:drawable="@drawable/ic_launcher_foreground"/>
    <monochrome android:drawable="@drawable/ic_launcher_monochrome"/>
</adaptive-icon>
""",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    stale = False
    try:
        for path, text in outputs().items():
            content = text.encode("utf-8")
            if not args.check:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
            elif not path.is_file() or path.read_bytes() != content:
                print(f"stale: {path.relative_to(ROOT)}", file=sys.stderr)
                stale = True
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"gen_icons: {error}", file=sys.stderr)
        return 1
    return int(stale)


if __name__ == "__main__":
    sys.exit(main())
