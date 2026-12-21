"""Check every public Say Uncheese host the way a judge would reach it.

Each check reads a real answer from the live host: the two pages, the judge page, the
share picture, the API and both picture origins. A check passes only on the content it
expects, never on a status code alone, because a host can answer 200 with the wrong page.

The probe retires at RETIRE_AFTER: noon US Eastern on Jan 8 2027, so all of Jan 7, the day
winners are named, is covered in every US time zone. After that it prints "retired" and
does nothing.
"""

import argparse
import json
import re
import sys
from datetime import UTC, datetime
from http.client import HTTPException
from pathlib import Path
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

RETIRE_AFTER = datetime(2027, 1, 8, 17, tzinfo=UTC)
PAGES = ("https://say-uncheese-web.vercel.app", "https://say-uncheese.netlify.app")
API = "https://api.34-139-149-224.sslip.io"
ORIGINS = (
    "https://pictures.34-139-149-224.sslip.io",
    "https://backgrounds.34-139-149-224.sslip.io",
)
AGENT = "say-uncheese-live-probe"
# The whole mark names one build: commit, workflow run and attempt.
BUILD = re.compile(rb'<meta name="say-uncheese-build" content="([0-9a-f]{40}-[^"<>\s]+)">')
PNG = b"\x89PNG\r\n\x1a\n"


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = build_opener(ProxyHandler({}), _NoRedirect)


def fetch(url, timeout=20):
    """Return (status, content type, body). A redirect counts as its own status."""
    request = Request(url, headers={"User-Agent": AGENT})
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            return response.status, response.headers.get("Content-Type", ""), response.read()
    except HTTPError as error:
        with error:
            return error.code, error.headers.get("Content-Type", ""), b""


def json_object(body):
    try:
        value = json.loads(body)
    except (UnicodeDecodeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def page(body, kind):
    if not kind.startswith("text/html"):
        return None, "not an HTML page"
    match = BUILD.search(body)
    if not match:
        return None, "no build mark"
    return match.group(1).decode(), None


def plan(pages, api, origins):
    """List (name, url, check) where check(status, kind, body) returns an error or None."""

    def html(status, kind, body):
        if status != 200:
            return f"status {status}"
        return page(body, kind)[1]

    def picture(status, kind, body):
        if status != 200:
            return f"status {status}"
        if not body.startswith(PNG) or body[12:16] != b"IHDR" or len(body) < 10_000:
            return "not the share picture"
        return None

    def health(status, kind, body):
        if status != 200:
            return f"status {status}"
        value = json_object(body)
        # Exact keys, and True itself: 1 == True in Python.
        if value is None or set(value) != {"ok"} or value["ok"] is not True:
            return "health is not ok"
        return None

    def rooms(status, kind, body):
        if status != 200:
            return f"status {status}"
        value = json_object(body)
        count = None if value is None else value.get("workshops_open")
        if set(value or {}) != {"workshops_open"} or type(count) is not int or count < 0:
            return "no room count"
        return None

    def plain_ok(status, kind, body):
        if status != 200:
            return f"status {status}"
        return None if body.strip() == b"ok" else "health is not ok"

    checks = []
    for base in pages:
        host = urlsplit(base).hostname
        checks.append((f"{host} page", base + "/", html))
        checks.append((f"{host} judge", base + "/judge", html))
        checks.append((f"{host} picture", base + "/preview.png", picture))
    checks.append(("api health", api + "/health", health))
    checks.append(("api rooms", api + "/status.json", rooms))
    for base in origins:
        checks.append((f"{urlsplit(base).hostname} health", base + "/health", plain_ok))
    return checks


def run(pages=PAGES, api=API, origins=ORIGINS, get=fetch, now=None, send_to=""):
    """Run every check. With send_to, each check keeps its rule but asks send_to instead."""
    now = now or datetime.now(UTC)
    report = {"started_utc": now.isoformat(), "checks": [], "builds": {}}
    if now >= RETIRE_AFTER:
        report["result"] = "retired"
        return report
    for name, url, check in plan(pages, api, origins):
        start = monotonic()
        try:
            status, kind, body = get(send_to or url)
            error = check(status, kind, body)
            if error is None and name.endswith((" page", " judge")):
                report["builds"][name] = page(body, kind)[0]
        except (OSError, URLError, HTTPException, ValueError) as exc:
            error = "request failed: " + type(exc).__name__
        seconds = round(monotonic() - start, 3)
        report["checks"].append({"name": name, "ok": error is None, "error": error, "s": seconds})
    if len(set(report["builds"].values())) > 1:
        report["checks"].append(
            {"name": "same build", "ok": False, "error": "pages serve different builds", "s": 0}
        )
    failed = [c for c in report["checks"] if not c["ok"]]
    # A probe that checked nothing must never read as a pass.
    report["result"] = "FAIL" if failed or len(report["checks"]) < 10 else "PASS"
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--json", type=Path, help="write the report here")
    parser.add_argument(
        "--wrong-url",
        default="",
        help="point every check at this URL to prove the probe fails (blank: the live hosts)",
    )
    args = parser.parse_args(argv)
    if args.wrong_url:
        url = urlsplit(args.wrong_url)
        if url.scheme != "https" or not url.hostname or url.query or url.fragment:
            print("FAIL: --wrong-url must be a plain https URL")
            return 1
        report = run(send_to=args.wrong_url)
    else:
        report = run()
    if args.json:
        args.json.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    for check in report["checks"]:
        mark = "ok  " if check["ok"] else "FAIL"
        print(f"{mark} {check['name']} {check['s']:.3f}s {check['error'] or ''}".rstrip())
    builds = sorted(set(report["builds"].values()))
    print(f"{report['result']} {len(report['checks'])} checks, build {', '.join(builds) or 'none'}")
    return 0 if report["result"] in ("PASS", "retired") else 1


if __name__ == "__main__":
    sys.exit(main())
