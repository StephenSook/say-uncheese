"""Count uncompressed local files reachable at startup in the Vite build."""

import argparse
import re
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

# Plan task FE13 sets this target: the first screen loads under 3 MB. A chosen budget,
# not a measurement.
LIMIT = 3_000_000
# Vite emits literal URLs for imported fonts and images. Follow static imports
# and re-exports, never import() or the preload array for a lazy route.
STATIC = re.compile(r"""\b(?:import\s*|from\s*)["']([^"']+)["']""")
MEDIA = re.compile(
    r"""["'`]([^"'`\s]+\.(?:woff2?|ttf|otf|png|jpe?g|webp|gif|svg|avif|ico)(?:[?#][^"'`]*)?)["'`]""",
    re.I,
)
CSS = re.compile(r"""(?:url\(\s*|@import\s+)(?:"([^"]+)"|'([^']+)'|([^\s)]+))""", re.I)


def css_urls(text):
    return [a or b or c for a, b, c in CSS.findall(re.sub(r"/\*.*?\*/", "", text, flags=re.S))]


class Entry(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = []
        self.inline = None

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag in ("script", "style"):
            self.inline = tag
        if tag == "script" or (tag in ("img", "source") and fields.get("loading") != "lazy"):
            self.urls.append(fields.get("src"))
            for candidate in (fields.get("srcset") or "").split(","):
                if candidate.strip():
                    self.urls.append(candidate.split()[0])
        if tag == "link" and set((fields.get("rel") or "").lower().split()) & {
            "stylesheet",
            "preload",
            "modulepreload",
            "icon",
        }:
            self.urls.append(fields.get("href"))
        self.urls.extend(css_urls(fields.get("style") or ""))

    def handle_data(self, data):
        if self.inline == "style":
            self.urls.extend(css_urls(data))
        elif self.inline == "script":
            self.urls.extend(script_urls(data))

    def handle_endtag(self, tag):
        if tag == self.inline:
            self.inline = None


def script_urls(text):
    return STATIC.findall(text) + MEDIA.findall(text)


def references(path):
    if path.suffix == ".html":
        entry = Entry()
        entry.feed(path.read_text())
        return entry.urls
    if path.suffix == ".css":
        return css_urls(path.read_text())
    if path.suffix in (".js", ".mjs"):
        return script_urls(path.read_text())
    return []


def initial_files(root):
    sizes = {}
    pending = [root / "index.html"]
    while pending:
        path = pending.pop()
        if path in sizes:
            continue
        if not path.is_relative_to(root) or not path.is_file():
            raise SystemExit(f"Missing or outside dist: {path}")
        sizes[path] = path.stat().st_size
        for raw in references(path):
            if not raw:
                continue
            url = urlsplit(raw)
            if url.scheme or url.netloc or not url.path:
                continue
            name = unquote(url.path)
            parent = root if name.startswith("/") else path.parent
            pending.append((parent / name.lstrip("/")).resolve())
    return sizes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", type=Path, required=True)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    root = args.dist.resolve()
    sizes = initial_files(root)
    for path, size in sorted(sizes.items()):
        print(f"{size:>9}  {path.relative_to(root)}")
    total = sum(sizes.values())
    print(f"Total: {total} bytes (budget {LIMIT})")
    return int(args.check and total > LIMIT)


if __name__ == "__main__":
    raise SystemExit(main())
