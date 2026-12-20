"""Verify the build and framing policy served by each web origin."""

import argparse
import hashlib
import io
import json
import re
import sys
import tomllib
from contextlib import closing, redirect_stderr, redirect_stdout
from html.parser import HTMLParser
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote, urlsplit

CONFIG = tomllib.loads((Path(__file__).resolve().parents[1] / "deploy/front.toml").read_text())
DIST = Path("web/dist")
MANIFEST = "front-manifest.json"
LIMITS = {"/front.json": 4096, "/": 512 * 1024, "/" + MANIFEST: 1024 * 1024}
# Some hosts add scripts only for requests that look like a browser.
BROWSER = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/140.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def inventory(root):
    return {
        file.relative_to(root).as_posix(): digest(file.read_bytes())
        for file in root.rglob("*")
        if file.is_file() and file != root / MANIFEST
    }


def write_manifest(root, files):
    (root / MANIFEST).write_text(json.dumps(files, sort_keys=True) + "\n")


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.builds = []
        self.scripts = []
        self.inline = False

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "meta" and values.get("name") == "say-uncheese-build":
            self.builds.append(values.get("content"))
        if tag == "script":
            self.scripts.append(values.get("src"))

    def handle_data(self, data):
        if self.lasttag == "script" and data.strip():
            self.inline = True


def fetch(base, path, mirror, *, limit=None, browser=False):
    if limit is None:
        limit = LIMITS[path]
    url = urlsplit(base)
    if url.scheme not in {"http", "https"} or not url.hostname or url.username is not None:
        raise ValueError("expected a web origin")
    if url.query or url.fragment or url.path not in {"", "/"}:
        raise ValueError("unexpected path or query")
    client = HTTPSConnection if url.scheme == "https" else HTTPConnection
    with closing(client(url.hostname, url.port, timeout=10)) as conn:
        conn.request(
            "GET", path, headers={"Cache-Control": "no-cache", **(BROWSER if browser else {})}
        )
        with conn.getresponse() as response:
            if response.status != 200:
                raise ValueError(f"HTTP {response.status}")
            csp = response.getheader("Content-Security-Policy", "")
            frames = [
                words[1:]
                for directive in csp.split(";")
                if (words := directive.split()) and words[0].lower() == "frame-ancestors"
            ]
            parents = ["'self'"] + (CONFIG["embed_parents"] if mirror else [])
            if frames != [parents]:
                raise ValueError("missing or wrong CSP frame-ancestors")
            if mirror and response.getheader("X-Frame-Options"):
                raise ValueError("mirror sets X-Frame-Options")
            body = response.read(limit + 1)
            if response.length or len(body) > limit:
                raise ValueError("truncated or oversized response")
            return body


def check(base, sha, repair=None):
    mirror = urlsplit(base).hostname == urlsplit(CONFIG["netlify_url"]).hostname
    raw = fetch(base, "/front.json", mirror)
    stamp = json.loads(raw)
    if not isinstance(stamp, dict) or stamp.get("sha") != sha:
        raise ValueError("wrong commit")
    build = stamp.get("build")
    if not isinstance(build, str) or not re.fullmatch(r"[a-zA-Z0-9._-]+", build):
        raise ValueError("missing or invalid build id")
    page = Page()
    html = fetch(base, "/", mirror)
    page.feed(html.decode("utf-8"))
    page.close()
    if page.builds != [build]:
        raise ValueError("wrong or missing build meta tag")
    # Every script a browser receives must be one of our own built files.
    seen = Page()
    seen.feed(fetch(base, "/", mirror, browser=True).decode("utf-8"))
    seen.close()
    if seen.inline or any(src is None or src not in page.scripts for src in seen.scripts):
        raise ValueError("a script was added for browsers")
    root = repair or DIST
    expected = inventory(root)
    if json.loads((root / MANIFEST).read_bytes()) != expected:
        raise ValueError("stale local manifest")
    if repair:
        # Only the two stamps may change when adopting the healthy build id.
        previous = json.loads((root / "front.json").read_bytes())
        if stamp != {**previous, "build": build}:
            raise ValueError("different local stamp")
        index = (root / "index.html").read_bytes()
        if index.replace(previous["build"].encode(), build.encode(), 1) != html:
            raise ValueError("different index.html")
        expected.update({"front.json": digest(raw), "index.html": digest(html)})
    remote = json.loads(fetch(base, "/" + MANIFEST, mirror))
    if remote != expected:
        raise ValueError("different asset manifest")
    if expected.get("index.html") != digest(html) or expected.get("front.json") != digest(raw):
        raise ValueError("different build files")
    for name, checksum in expected.items():
        if name == "front.json":
            continue  # Already fetched and checked above.
        limit = len(html) if name == "index.html" else (root / name).stat().st_size
        data = fetch(base, "/" + quote(name), mirror, limit=limit)
        if digest(data) != checksum:
            raise ValueError(f"different asset /{name}")
    if repair:
        (root / "front.json").write_bytes(raw)
        (root / "index.html").write_bytes(html)
        write_manifest(root, expected)
    return build


def main(argv):
    if argv == ["--write-manifest"]:
        write_manifest(DIST, inventory(DIST))
        return 0
    if argv == ["--selftest"]:
        return selftest()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bases", nargs="+")
    parser.add_argument("--sha", required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--build", help="Require this exact artifact")
    mode.add_argument("--repair", type=Path, help="Match a local build to one healthy origin")
    args = parser.parse_args(argv)
    if args.repair and len(args.bases) != 1:
        parser.error("a repair needs one source")
    if not re.fullmatch("[0-9a-f]{40}", args.sha):
        parser.error("expected a full commit SHA")
    expected = args.build
    failed = False
    for base in args.bases:
        try:
            build = check(base, args.sha, args.repair)
            if expected is not None and expected != build:
                raise ValueError("different builds")
            expected = build
            print(f"{base} serves {build}")
        except (ValueError, OSError, HTTPException) as exc:
            print(f"check_front: {base} failed: {exc}", file=sys.stderr)
            failed = True
    return int(failed)


def selftest():
    """Feed raw replies through the HTTP parser without opening a socket."""
    from unittest.mock import Mock, patch

    sha = "a" * 40
    hosts = [urlsplit(CONFIG[key]).hostname for key in ("vercel_url", "netlify_url")]
    bases = ["http://" + host for host in hosts]
    policy = "default-src 'self'; frame-ancestors 'self'"
    embed = policy + " https://dev.to"

    asset = "app"

    def exercise(
        label,
        error="",
        *,
        target=1,
        path="/",
        body=None,
        csp=None,
        status=200,
        split=False,
        added=None,
    ):
        requests = []
        stamp = json.dumps({"sha": sha, "build": "release"})
        html = (
            '<html><head><meta content="release" name="say-uncheese-build">'
            '<script type="module" src="/app.js"></script></head>'
        )
        if added is not None:
            body = html + added

        def connect(address, *args, **kwargs):
            sock = Mock()
            index = hosts.index(address[0])

            def send(data):
                nonlocal body
                route = data.split()[1].decode()
                requests.append((index, route))
                text = replies[route]
                if split and index == 1:
                    text = text.replace("release", "other")
                selected = target == index and route == path
                if selected and body is not None and (added is None or b"Mozilla" in data):
                    text = json.dumps(body(json.loads(text))) if callable(body) else body
                rule = [policy, embed][index] if not selected or csp is None else csp
                reply = f"HTTP/1.1 {status if selected else 200} test\r\n"
                if rule:
                    reply += f"Content-Security-Policy: {rule}\r\n"
                reply += f"Content-Length: {len(text)}\r\n\r\n{text}"
                sock.makefile.return_value = io.BytesIO(reply.encode())

            sock.sendall.side_effect = send
            return sock

        output = io.StringIO()
        with (
            TemporaryDirectory() as directory,
            patch.object(sys.modules[__name__], "DIST", Path(directory)),
            patch("socket.create_connection", connect),
            redirect_stdout(output),
            redirect_stderr(output),
        ):
            (DIST / "front.json").write_text(stamp)
            (DIST / "index.html").write_text(html)
            (DIST / "app.js").write_text(asset)
            write_manifest(DIST, inventory(DIST))
            replies = {
                "/front.json": stamp,
                "/": html,
                "/index.html": html,
                "/app.js": asset,
                "/" + MANIFEST: (DIST / MANIFEST).read_text(),
            }
            result = main([*bases, "--sha", sha])
        if result != bool(error) or error not in output.getvalue():
            raise AssertionError(f"{label}: {output.getvalue()}")
        wanted = [(i, p) for i in range(2) for p in [*replies, "/"]]
        if not error and sorted(requests) != sorted(wanted):
            raise AssertionError(requests)
        print(f"selftest: {label} returned {result} as expected")

    exercise("same build")
    exercise("changed asset hash", "different asset /app.js", path="/app.js", body="bad")
    exercise("missing asset (404)", "HTTP 404", path="/app.js", status=404)
    for label, change in [
        ("changed manifest hash", lambda files: {**files, "app.js": digest(b"bad")}),
        ("extra manifest path", lambda files: {**files, "extra.js": digest(b"extra")}),
        ("missing manifest path", lambda files: {k: v for k, v in files.items() if k != "app.js"}),
    ]:
        exercise(label, "different asset manifest", path="/" + MANIFEST, body=change)
    exercise("different builds", "different build files", split=True)
    exercise("wrong SHA", "wrong commit", path="/front.json", body='{"sha":"bad"}')
    exercise("bad JSON", "Expecting value", path="/front.json", body="<html>")
    exercise("challenge page", "meta tag", body="<title>Challenge</title>")
    exercise("old HTML", "meta tag", body='<meta name="say-uncheese-build" content="old">')
    hud = '<script async src="/.netlify/scripts/hud?variant=public"></script>'
    exercise("host adds a script for browsers", "script was added", added=hud)
    exercise("host adds an inline script", "script was added", added="<script>x()</script>")
    exercise("main host adds a script", "script was added", target=0, added=hud)
    exercise("host adds only a comment", added="<!-- hosted here -->")
    exercise("mirror blocks DEV", "CSP", csp=policy)
    exercise("main allows DEV", "CSP", target=0, csp=embed)
    exercise("wrong parent", "CSP", csp=embed + ".invalid")
    for path, size in LIMITS.items():
        exercise("missing CSP " + path, "CSP", path=path, csp="")
        exercise("redirect " + path, "HTTP 302", path=path, status=302)
        exercise("too big " + path, "oversized", path=path, body="a" * (size + 1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
