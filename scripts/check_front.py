"""Verify the build and framing policy served by each web origin."""

import argparse
import io
import json
import re
import sys
import tomllib
from contextlib import closing, redirect_stderr, redirect_stdout
from html.parser import HTMLParser
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from pathlib import Path
from urllib.parse import urlsplit

CONFIG = tomllib.loads((Path(__file__).resolve().parents[1] / "deploy/front.toml").read_text())
LIMITS = {"/front.json": 4096, "/": 512 * 1024}


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.builds = []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "meta" and values.get("name") == "say-uncheese-build":
            self.builds.append(values.get("content"))


def fetch(base, path, mirror, *, limit=None):
    if limit is None:
        limit = LIMITS[path]
    url = urlsplit(base)
    if url.scheme not in {"http", "https"} or not url.hostname or url.username is not None:
        raise ValueError("expected a web origin")
    if url.query or url.fragment or url.path not in {"", "/"}:
        raise ValueError("unexpected path or query")
    client = HTTPSConnection if url.scheme == "https" else HTTPConnection
    with closing(client(url.hostname, url.port, timeout=10)) as conn:
        conn.request("GET", path, headers={"Cache-Control": "no-cache"})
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
    if repair:
        # A single-host repair must copy the existing release, including its identity.
        # Compare every file before replacing either of the two stamped files.
        local = repair / "front.json"
        index = repair / "index.html"
        previous = json.loads(local.read_bytes())
        if stamp != {**previous, "build": build}:
            raise ValueError("different local stamp")
        if index.read_bytes().replace(previous["build"].encode(), build.encode(), 1) != html:
            raise ValueError("different index.html")
        for file in repair.rglob("*"):
            if file.is_file() and file not in (local, index):
                path = "/" + file.relative_to(repair).as_posix()
                data = file.read_bytes()
                if fetch(base, path, mirror, limit=len(data)) != data:
                    raise ValueError(f"different asset {path}")
        local.write_bytes(raw)
        index.write_bytes(html)
    return build


def main(argv):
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

    def exercise(
        label, error="", *, target=1, path="/", body=None, csp=None, status=200, split=False
    ):
        requests = []

        def connect(address, *args, **kwargs):
            sock = Mock()
            index = hosts.index(address[0])

            def send(data):
                route = data.split()[1].decode()
                requests.append((index, route))
                build = "other" if split and index == 1 else "release"
                text = (
                    json.dumps({"sha": sha, "build": build})
                    if route == "/front.json"
                    else f'<html><head><meta content="{build}" name="say-uncheese-build"></head>'
                )
                selected = target == index and route == path
                if selected and body is not None:
                    text = body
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
            patch("socket.create_connection", connect),
            redirect_stdout(output),
            redirect_stderr(output),
        ):
            result = main([*bases, "--sha", sha])
        if result != bool(error) or error not in output.getvalue():
            raise AssertionError(f"{label}: {output.getvalue()}")
        if not error and requests != [(i, route) for i in range(2) for route in LIMITS]:
            raise AssertionError(requests)
        print(f"selftest: {label} returned {result} as expected")

    exercise("same build")
    exercise("different builds", "different builds", split=True)
    exercise("wrong SHA", "wrong commit", path="/front.json", body='{"sha":"bad"}')
    exercise("bad JSON", "Expecting value", path="/front.json", body="<html>")
    exercise("challenge page", "meta tag", body="<title>Challenge</title>")
    exercise("old HTML", "meta tag", body='<meta name="say-uncheese-build" content="old">')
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
