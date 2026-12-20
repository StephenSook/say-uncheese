"""Check the shared wordmark and the files used to launch each app."""

import json
import math
import re
import shutil
import struct
import subprocess
import sys
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CATALOG = ROOT / "ios/SayUncheese/Assets.xcassets"
APP_ICON = CATALOG / "AppIcon.appiconset"
RES = ROOT / "android/app/src/main/res"
LAUNCHER = RES / "mipmap-anydpi-v26/ic_launcher.xml"
ANDROID = "{http://schemas.android.com/apk/res/android}"
SVG = "{http://www.w3.org/2000/svg}"
WORDMARK = json.loads((ROOT / "design/cards.json").read_text())["art"]["wordmark"]
TOKENS = json.loads((ROOT / "design/tokens.json").read_text())
COLORS = {name: entry["hex"] for name, entry in TOKENS["palette"].items()}
TAGLINE = "I took my photo back from the Christmas card."
SITE = "https://say-uncheese-web.vercel.app"
DESCRIPTION = (
    "I said cheese for the Christmas card, then took my photo back, "
    "and every card that had not gone out came back without me."
)


def generate(root, *args):
    command = [sys.executable, "-I", "-B", "scripts/gen_icons.py", *args]
    return subprocess.run(command, cwd=root, text=True, capture_output=True, check=False)


def test_outputs_are_current():
    result = generate(ROOT, "--check")
    assert result.returncode == 0, result.stderr


def test_check_reports_changes_and_missing_files_without_writing(tmp_path):
    for name in (
        "scripts/gen_icons.py",
        "design/cards.json",
        "design/tokens.json",
        "ios/SayUncheese/Fonts/ProtestRiot-Regular.ttf",
    ):
        assert (ROOT / name).is_file(), name
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, tmp_path / name)
    assert generate(tmp_path).returncode == 0
    assert generate(tmp_path, "--check").returncode == 0
    assert not list(tmp_path.rglob("*.png"))
    changed = tmp_path / "web/public/icon.svg"
    missing = tmp_path / LAUNCHER.relative_to(ROOT)
    changed.write_text("changed")
    missing.unlink()
    result = generate(tmp_path, "--check")
    assert result.returncode == 1
    for path in (changed, missing):
        assert f"stale: {path.relative_to(tmp_path)}" in result.stderr
    assert changed.read_text() == "changed"
    assert not missing.exists()


@pytest.mark.parametrize(
    ("name", "width", "height"),
    [
        ("web/public/icon.svg", 16, 16),
        ("design/generated/icon-1024.svg", 1024, 1024),
        ("design/generated/preview-1200x630.svg", 1200, 630),
    ],
)
def test_svg_uses_wordmark_on_paper(name, width, height):
    svg = ET.parse(ROOT / name).getroot()
    assert (svg.get("width"), svg.get("height")) == (str(width), str(height))
    assert svg.find(SVG + "rect").get("fill") == COLORS["paper-eggnog"]
    for path, layer in zip(svg.iter(SVG + "path"), WORDMARK, strict=True):
        assert path.get("d") == layer["path"]
        assert path.get("fill") == COLORS.get(layer.get("fill"), "none")
        assert path.get("stroke") == COLORS[layer["line"]]
    labels = [text.text for text in svg.iter(SVG + "text")]
    assert labels == (["Say Uncheese", TAGLINE] if width != height else [])
    if labels:
        group = next(g for g in svg.iter(SVG + "g") if g.get("font-family"))
        assert group.get("font-family") == TOKENS["fonts"]["display"]["family"]
    assert "base64" not in (ROOT / name).read_text()


def test_ios_single_universal_icon():
    assert json.loads((CATALOG / "Contents.json").read_text())["info"]["version"] == 1
    catalog = json.loads((APP_ICON / "Contents.json").read_text())
    assert catalog["images"] == [
        {"filename": "icon.png", "idiom": "universal", "platform": "ios", "size": "1024x1024"}
    ]


def test_android_layers_fit_safe_circle():
    icon = ET.parse(LAUNCHER).getroot()
    assert icon.tag == "adaptive-icon"
    background = icon.find("background").attrib[ANDROID + "drawable"]
    assert background.startswith("@color/")
    colors = ET.parse(RES / "values/colors.xml")
    name = background.removeprefix("@color/")
    assert colors.find(f"color[@name='{name}']").text == COLORS["paper-eggnog"]
    for kind in ("foreground", "monochrome"):
        ref = icon.find(kind).attrib[ANDROID + "drawable"]
        assert ref.startswith("@drawable/")
        vector = ET.parse(RES / (ref[1:] + ".xml")).getroot()
        for axis in ("Width", "Height"):
            assert vector.get(ANDROID + axis.lower()) == "108dp"
            assert vector.get(ANDROID + "viewport" + axis) == "108"
        group = vector.find("group")
        scale = float(group.attrib[ANDROID + "scaleX"])
        assert scale == float(group.attrib[ANDROID + "scaleY"]) > 0
        dx = float(group.attrib[ANDROID + "translateX"]) - 54
        dy = float(group.attrib[ANDROID + "translateY"]) - 54
        for path, layer in zip(group.findall("path"), WORDMARK, strict=True):
            data = path.attrib[ANDROID + "pathData"]
            assert data == layer["path"]
            assert path.get(ANDROID + "strokeLineJoin") == "round"
            assert path.get(ANDROID + "strokeLineCap") == "round"
            assert path.get(ANDROID + "strokeColor") == COLORS[layer["line"]]
            fill = COLORS.get(layer.get("fill"))
            if kind == "monochrome":
                fill = COLORS["ink-chimney"] if layer == WORDMARK[-1] else None
            assert path.get(ANDROID + "fillColor") == fill
            # Each quadratic stays inside the hull of its endpoints and control point.
            assert re.fullmatch(r"[MLQZ0-9., -]+", data)
            coords = [float(n) for n in re.findall(r"-?\d+(?:\.\d+)?", data)]
            radius = scale * float(path.attrib[ANDROID + "strokeWidth"]) / 2
            for x, y in zip(coords[::2], coords[1::2], strict=True):
                assert math.hypot(dx + x * scale, dy + y * scale) + radius <= 33


def test_android_manifest_points_to_launcher():
    manifest = ET.parse(RES.parent / "AndroidManifest.xml")
    assert manifest.find("application").get(ANDROID + "icon") == "@mipmap/ic_launcher"
    assert LAUNCHER.is_file()


def test_ios_project_selects_app_icon():
    project = yaml.safe_load((ROOT / "ios/project.yml").read_text())
    settings = project["targets"]["SayUncheese"]["settings"]["base"]
    assert settings["ASSETCATALOG_COMPILER_APPICON_NAME"] == APP_ICON.stem
    assert (APP_ICON / "Contents.json").is_file()


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.meta = {}
        self.files = []
        self.icons = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "meta" and "content" in attrs:
            name = attrs.get("property") or attrs.get("name")
            self.meta[name] = attrs["content"]
        if tag == "link" and attrs.get("rel") == "icon":
            self.icons.append((attrs["type"], attrs["href"]))
        for key in ("src", "href"):
            if key in attrs:
                self.files.append(attrs[key])


@pytest.fixture
def page():
    parser = Page()
    parser.feed((ROOT / "web/index.html").read_text())
    parser.close()
    return parser


def test_page_icon_and_preview(page):
    assert page.icons == [("image/svg+xml", "/icon.svg")]
    assert page.meta["description"] == page.meta["og:description"] == DESCRIPTION
    assert page.meta["og:title"] == "Say Uncheese"
    assert page.meta["og:type"] == "website"
    assert page.meta["og:url"] == SITE + "/"
    assert page.meta["og:image"] == SITE + "/preview.png"
    assert page.meta["og:image:alt"].strip()
    assert page.meta["twitter:card"] == "summary_large_image"
    for url in page.files:
        name = urlsplit(url).path.lstrip("/")
        base = ROOT / "web"
        assert (base / name).is_file() or (base / "public" / name).is_file(), url


def test_browser_rendered_png_files(page):
    # Only these exact files may be absent until the two SVGs are rendered.
    preview = ROOT / "web/public" / urlsplit(page.meta["og:image"]).path.lstrip("/")
    expected = {APP_ICON / "icon.png", ROOT / "web/public/preview.png"}
    named = {preview}
    for path in CATALOG.rglob("Contents.json"):
        for image in json.loads(path.read_text()).get("images", []):
            if "filename" in image:
                named.add(path.parent / image["filename"])
    assert expected <= named
    assert all(path.is_file() for path in named), sorted(p.name for p in named if not p.is_file())
    # A browser renders these from the generated SVGs. The App Store refuses an icon with alpha.
    sizes = {APP_ICON / "icon.png": (1024, 1024), ROOT / "web/public/preview.png": (1200, 630)}
    for path, size in sizes.items():
        head = path.read_bytes()[:26]
        assert head[:8] == b"\x89PNG\r\n\x1a\n" and head[12:16] == b"IHDR", path.name
        assert struct.unpack(">II", head[16:24]) == size, path.name
        assert head[25] == 2, f"{path.name} must be RGB without alpha"
