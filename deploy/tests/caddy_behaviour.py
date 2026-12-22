"""Exercise the deployed routes with a real proxy and recording upstreams."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import time
import tomllib
from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.request import urlopen

DEPLOY = Path(__file__).resolve().parents[1]
LOOPBACK = "127.0.0.1"
SITES = {
    "example.test": 18080,
    "api.example.test": 18081,
    "pictures.example.test": 18090,
    "backgrounds.example.test": 18092,
}
ALLOWED = [("GET", "/health"), ("GET", "/version")]
ROOM = "/v1/workshops/" + "a" * 16
OWNER_DENIED = [
    (method, path)
    for method in ("GET", "POST")
    for path in (
        "/v1/owner",
        "/v1/owner/workshops",
        "/v1/owner/workshops/",
        "/v1%2Fowner/workshops",
        "/V1//OwNeR/workshops",
        f"{ROOM}/photo",
        f"{ROOM}/photo/",
        f"{ROOM}//photo",
        f"{ROOM}%2fphoto",
        "/v1/WORKSHOPS/short/PhOtO/",
        # Dot segments: Caddy may clean these before proxying, so refuse them outright.
        "/v1/./owner/workshops",
        "/v1/x/../owner/workshops",
        "/v1/%2e/owner/workshops",
        f"{ROOM}/./photo",
        f"/v1/workshops/x/..{ROOM[13:]}/photo",
    )
]
DENIED = [
    *OWNER_DENIED,
    ("HEAD", "/version"),
    ("POST", "/version"),
    ("GET", "/VERSION"),
    ("GET", "/admin/a/counters"),
    ("GET", "//admin/a/counters"),
    ("GET", "/HEALTH"),
]


def cases(prefix, other):
    asset = f"/{prefix}/x"
    allowed = [("GET", asset), ("HEAD", asset), *ALLOWED]
    denied = [
        *DENIED,
        ("GET", f"/{other}/x"),
        ("GET", f"/{prefix}/../admin/a/counters"),
        ("GET", f"/{prefix}/%2e%2e/admin/a/counters"),
        ("GET", f"/{prefix}%2Fx"),
        ("GET", f"/{prefix.upper()}/x"),
        ("POST", asset),
        ("PUT", asset),
        ("DELETE", asset),
    ]
    return allowed, denied


def api_cases():
    room = ROOM
    allowed = [
        ("POST", "/v1/workshops"),
        *(("POST", f"{room}/{step}") for step in ("picture", "grant", "approve", "takeback")),
        ("GET", f"{room}/events?after=1&wait=0"),
        ("GET", f"{room}/receipt"),
        ("GET", f"{room}/cards/photo"),
        ("GET", "/health"),
        ("GET", "/status.json"),
        ("GET", "/numbers.json"),
    ]
    denied = [
        *DENIED,
        ("GET", "/version"),
        ("GET", "/v1/workshops"),
        ("GET", "/v1/workshops/short/events"),
        ("POST", f"{room}/events"),
        ("GET", f"{room}/grant"),
        ("GET", f"{room}/cards/" + "c" * 65),
        ("GET", "/statusXjson"),
        ("GET", "/p/x"),
        ("GET", "/b/x"),
    ]
    return allowed, denied


def verify(archive, digest):
    with archive.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != digest:
            raise ValueError("Caddy archive SHA-256 mismatch")


def download(work, version, sha256):
    if not re.fullmatch(r"\d+\.\d+\.\d+", version) or not re.fullmatch("[a-f0-9]{64}", sha256):
        raise ValueError("Set the release version and verified SHA-256 in deploy/caddy.lock")
    name = f"caddy_{version}_linux_amd64.tar.gz"
    url = f"https://github.com/caddyserver/caddy/releases/download/v{version}/{name}"
    path = work / name
    with urlopen(url, timeout=30) as response, path.open("wb") as target:
        shutil.copyfileobj(response, target)
    verify(path, sha256)
    binary = work / "caddy"
    with tarfile.open(path, "r:gz") as archive:
        member = archive.getmember("caddy")
        if not member.isfile():
            raise ValueError("Expected a regular Caddy binary")
        with archive.extractfile(member) as source, binary.open("xb") as target:
            shutil.copyfileobj(source, target)
    binary.chmod(0o700)
    return binary


def local_config():
    template = (DEPLOY / "Caddyfile.tmpl").read_bytes()
    config = template.replace(b"${VM_HOST}", b"example.test")
    for site, port in SITES.items():
        address = f"\n{site}:443 {{".encode()
        if config.count(address) != 1:
            raise ValueError(f"Expected one site for {site}")
        config = config.replace(address, f"\nhttp://{LOOPBACK}:{port} {{".encode())
    return config


def configure(binary, work):
    path = work / "Caddyfile"
    path.write_bytes(local_config())
    result = subprocess.run(
        [binary, "adapt", "--adapter", "caddyfile", "--config", path],
        stdout=subprocess.PIPE,
        check=True,
    )
    config = json.loads(result.stdout)
    # A site address matches Host. Restrict the actual listeners as well.
    config["admin"] = {"disabled": True}
    servers = config["apps"]["http"]["servers"]
    for server in servers.values():
        [address] = server["listen"]
        if address not in {f":{port}" for port in SITES.values()}:
            raise ValueError(f"Unexpected listener {address}")
        server["listen"] = [LOOPBACK + address]
    path = work / "local.json"
    path.write_text(json.dumps(config))
    subprocess.run([binary, "validate", "--config", path], check=True)
    return path


class Recorder(BaseHTTPRequestHandler):
    def record(self):
        self.server.hits.append((self.command, self.requestline.split()[1]))
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_GET = do_HEAD = do_POST = do_PUT = do_DELETE = record


def check_response(case, status, hits, allowed=ALLOWED):
    expected = (200, [case]) if case in allowed else (404, [])
    if (status, hits) != expected:
        raise AssertionError(f"{case} expected {expected}, got {(status, hits)}")


def request(site, case):
    client = HTTPConnection(LOOPBACK, SITES[site], timeout=5)
    try:
        client.request(*case)
        with client.getresponse() as response:
            response.read()
            return response.status
    finally:
        client.close()


def preflight():
    for origin in ("https://say-uncheese-web.vercel.app", "https://say-uncheese.netlify.app"):
        for method, path in (("POST", "/v1/workshops"), ("GET", "/status.json")):
            client = HTTPConnection(LOOPBACK, SITES["api.example.test"], timeout=5)
            try:
                headers = {"Origin": origin, "Access-Control-Request-Method": method}
                client.request("OPTIONS", path, headers=headers)
                with client.getresponse() as response:
                    if (
                        response.status != 204
                        or response.getheader("Access-Control-Allow-Origin") != origin
                    ):
                        raise AssertionError(f"Failed preflight for {origin} at {path}")
            finally:
                client.close()


def exercise(process, site, requests, hits, *unexpected):
    allowed, denied = requests
    start = len(hits)  # The bare site and api share a recorder.
    for case in allowed + denied:
        before = len(hits)
        other_before = sum(map(len, unexpected))
        for _ in range(50):
            if process.poll() is not None:
                raise RuntimeError("Caddy stopped before the test finished")
            try:
                status = request(site, case)
                break
            except ConnectionRefusedError:
                time.sleep(0.1)
        else:
            raise TimeoutError("Caddy did not start")
        if sum(map(len, unexpected)) != other_before:
            raise AssertionError(f"{site} {case} reached the wrong upstream")
        check_response(case, status, hits[before:], allowed)
    if hits[start:] != allowed:
        raise AssertionError(f"Unexpected upstream requests for {site}: {hits[start:]}")
    print(f"{site} passed {len(allowed)} allowed and {len(denied)} denied requests")


@contextmanager
def recording(port):
    with HTTPServer((LOOPBACK, port), Recorder) as stub:
        stub.hits = []
        thread = Thread(target=stub.serve_forever)
        thread.start()
        try:
            yield stub.hits
        finally:
            stub.shutdown()
            thread.join()


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--installed", action="store_true", help="Test the VM's own Caddy")
    mode.add_argument("--install-to", type=Path, metavar="DIR", help="Install Caddy and exit")
    args = parser.parse_args()
    with TemporaryDirectory() as directory:
        work = Path(directory)
        if args.installed:
            binary = "caddy"
        else:
            binary = download(work, **tomllib.loads((DEPLOY / "caddy.lock").read_text()))
            if args.install_to:
                args.install_to.mkdir(parents=True, exist_ok=True)
                shutil.copy2(binary, args.install_to / "caddy")
                return
        os.environ.update(XDG_CONFIG_HOME=directory, XDG_DATA_HOME=directory)
        config = configure(binary, work)
        with (
            recording(8080) as api,
            recording(8090) as pictures,
            recording(8092) as backgrounds,
            subprocess.Popen([binary, "run", "--config", config]) as process,
        ):
            try:
                exercise(
                    process, "pictures.example.test", cases("p", "b"), pictures, backgrounds, api
                )
                exercise(
                    process, "backgrounds.example.test", cases("b", "p"), backgrounds, pictures, api
                )
                exercise(process, "api.example.test", api_cases(), api, pictures, backgrounds)
                bare = (api_cases()[0], OWNER_DENIED)
                exercise(process, "example.test", bare, api, pictures, backgrounds)
                preflight()
            finally:
                process.terminate()


if __name__ == "__main__":
    main()
