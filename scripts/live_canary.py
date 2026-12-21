"""Check one public workshop from creation through take-back without approving access."""

import argparse
import json
import math
import re
import signal
import struct
import zlib
from contextlib import contextmanager
from datetime import UTC, datetime
from http.client import HTTPException
from pathlib import Path
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = build_opener(ProxyHandler({}), _NoRedirect)


def drawing():
    """Draw a two-color checkerboard using RGB scan lines with no filters."""

    def chunk(kind, data):
        crc = zlib.crc32(kind + data)
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)

    header = struct.pack(">IIBBBBB", 16, 16, 8, 2, 0, 0, 0)
    blue, gold = b"\x14\x54\x96" * 8, b"\xff\xc4\x38" * 8
    pixels = (b"\0" + blue + gold) * 8 + (b"\0" + gold + blue) * 8
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(pixels))
        + chunk(b"IEND", b"")
    )


class Failure(Exception):
    """Only fixed messages from this script can reach the terminal."""


def expired(signum, frame):
    raise Failure("deadline exceeded")


def unique(pairs):
    # A second workshops_open value must never mask a busy worker.
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise Failure("invalid response")
    return fields


# services/workshop/service.py gives a starting ready room 300 s (_SPARE_START), then
# cleanup removes it. A refusal longer than both is not a room that is starting.
WARM_LIMIT = 420.0


class Canary:
    def __init__(self, api, timeout):
        self.start = monotonic()
        self.deadline = self.start + timeout
        self.url = api.rstrip("/")
        self.token = None
        self.ready_at = None
        self.step = "status"
        self.steps = {}

    def remaining(self):
        left = self.deadline - monotonic()
        if left <= 0:
            raise Failure("deadline exceeded")
        return left

    @contextmanager
    def measure(self, name, start=None):
        self.step = name
        if start is None:
            start = monotonic()
        try:
            yield
            self.remaining()
        finally:
            end = self.ready_at if name == "ready" and self.ready_at is not None else monotonic()
            self.steps[name] = round(end - start, 3)
            print(f"{name} {self.steps[name]:.3f}s", flush=True)

    def request(self, route, data=None):
        media = "image/png" if route == "/picture" else "application/json"
        req = Request(self.url + route, data=data, headers={"Content-Type": media})
        if self.token:
            req.add_header("Authorization", "Bearer " + self.token)
        # A correct take-back can pass two minutes. The visit's own deadline still ends it.
        wait = self.remaining() if route == "/takeback" else min(120, self.remaining())
        return _OPENER.open(req, timeout=wait)

    def call(self, route, data=None):
        with self.request(route, data) as response:
            body = json.loads(response.read(), object_pairs_hook=unique)
        self.remaining()
        if not isinstance(body, dict):
            raise Failure("invalid response")
        return body

    def in_use(self):
        rooms = self.call("/status.json")["workshops_open"]
        return type(rooms) is not int or rooms != 0

    def receipt(self):
        receipt = self.call("/receipt")
        if receipt["state"] == "failed":
            raise Failure("workshop failed")
        return receipt

    def wait_ready(self):
        seq = 0
        while self.ready_at is None:
            with self.request(f"/events?after={seq}&wait=1") as events:
                for line in events:
                    self.remaining()
                    row = json.loads(line, object_pairs_hook=unique)
                    seq += 1
                    if type(row["seq"]) is not int or row["seq"] != seq:
                        raise Failure("event gap")
                    if row["name"] == "workshop.ready" and self.ready_at is None:
                        self.ready_at = monotonic()
            self.receipt()

    def visit(self):
        with self.measure("status"):
            url = urlsplit(self.url)
            if url.scheme != "https" or not url.hostname or url.username is not None:
                raise Failure("invalid API URL")
            if url.query or url.fragment:
                raise Failure("invalid API URL")
            if self.in_use():
                return "BUSY"
        with self.measure("create"):
            refused_at = None
            while True:
                try:
                    session = self.call("/v1/workshops", b"{}")
                    break
                except HTTPError as error:
                    error.close()
                    if error.code != 503:
                        raise
                if refused_at is None:
                    refused_at = monotonic()
                # A worker that is down gives the same answer as a busy one, so look again.
                # A workshop that is still starting is not counted yet, so look for a while.
                for _ in range(5):
                    if self.in_use():
                        return "BUSY"
                    sleep(min(2, self.remaining()))
                # A ready room keeps the slot while it starts, after every worker start and
                # every visit, and is not counted as open. Only a refusal that outlasts the
                # worker's own limit for that start is a failure.
                if monotonic() - refused_at >= WARM_LIMIT:
                    raise Failure("refused, but no workshop is open")
                sleep(min(20, self.remaining()))
            wid, self.token = session["workshop_id"], session["token"]
            if not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", wid) or not self.token:
                raise Failure("invalid session")
            self.url += "/v1/workshops/" + wid
        with self.measure("picture"):
            if not self.call("/picture", drawing())["asset_id"]:
                raise Failure("invalid upload")
        with self.measure("grant"):
            if self.call("/grant", b"{}")["granted"] is not True:
                raise Failure("grant refused")
            granted = monotonic()
        with self.measure("ready", granted):
            self.wait_ready()
        with self.measure("takeback"):
            # A later try can still complete the receipt, but a visitor needs the first to work.
            if self.call("/takeback", b"{}").get("status") != "complete":
                raise Failure("take-back not complete")
            while self.receipt().get("takeback") != "complete":
                sleep(min(1, self.remaining()))
        return "PASS"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api", required=True)
    parser.add_argument("--timeout", type=float, default=900, help="seconds for the whole visit")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)
    started = datetime.now(UTC).isoformat()
    probe = Canary(args.api, args.timeout)
    result = "FAIL"
    # Socket timeouts alone cannot stop a response that keeps trickling in.
    previous = signal.signal(signal.SIGALRM, expired)
    try:
        if not math.isfinite(args.timeout):
            raise Failure("invalid timeout")
        signal.setitimer(signal.ITIMER_REAL, probe.remaining())
        result = probe.visit()
    except Failure as exc:
        reason = str(exc)
    except (OSError, HTTPException):
        reason = "request failed"
    except (KeyError, TypeError, ValueError, OverflowError, RecursionError):
        reason = "invalid response"
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)

    if args.json:
        report = {"started_utc": started, "steps": probe.steps, "result": result}
        try:
            args.json.write_text(json.dumps(report) + "\n", encoding="utf-8")
        except (OSError, ValueError):
            print("FAIL json: write failed")
            return 1
    if result == "BUSY":
        print("BUSY")
        return 3
    if result == "FAIL":
        print(f"FAIL {probe.step}: {reason}")
        return 1
    print(f"PASS canary {monotonic() - probe.start:.3f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
