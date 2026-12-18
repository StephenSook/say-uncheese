"""Exercise the deployed routes with a real proxy and a recording upstream."""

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
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.request import urlopen

DEPLOY = Path(__file__).resolve().parents[1]
LOOPBACK = "127.0.0.1"
SITES = {"example.test": 18080, "pictures.example.test": 18090, "backgrounds.example.test": 18092}
ALLOWED = [("GET", "/p/x"), ("HEAD", "/p/x"), ("GET", "/health"), ("GET", "/version")]
DENIED = [
    ("HEAD", "/version"),
    ("POST", "/version"),
    ("GET", "/VERSION"),
    ("GET", "/admin/a/counters"),
    ("GET", "/p/../admin/a/counters"),
    ("GET", "/p/%2e%2e/admin/a/counters"),
    ("GET", "/p%2Fx"),
    ("GET", "//admin/a/counters"),
    ("GET", "/HEALTH"),
    ("GET", "/P/x"),
    ("POST", "/p/x"),
    ("PUT", "/p/x"),
    ("DELETE", "/p/x"),
]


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


def check_response(case, status, hits):
    expected = (200, [case]) if case in ALLOWED else (404, [])
    if (status, hits) != expected:
        raise AssertionError(f"{case} expected {expected}, got {(status, hits)}")


def request(case):
    client = HTTPConnection(LOOPBACK, SITES["pictures.example.test"], timeout=5)
    try:
        client.request(*case)
        with client.getresponse() as response:
            response.read()
            return response.status
    finally:
        client.close()


def exercise(process, hits):
    for case in ALLOWED + DENIED:
        before = len(hits)
        for _ in range(50):
            if process.poll() is not None:
                raise RuntimeError("Caddy stopped before the test finished")
            try:
                status = request(case)
                break
            except ConnectionRefusedError:
                time.sleep(0.1)
        else:
            raise TimeoutError("Caddy did not start")
        check_response(case, status, hits[before:])
    if hits != ALLOWED:
        raise AssertionError(f"Unexpected upstream requests: {hits}")
    print(f"Caddy passed {len(ALLOWED)} allowed and {len(DENIED)} denied requests")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--installed", action="store_true", help="Test the VM's own Caddy")
    args = parser.parse_args()
    with TemporaryDirectory() as directory:
        work = Path(directory)
        if args.installed:
            binary = "caddy"
        else:
            binary = download(work, **tomllib.loads((DEPLOY / "caddy.lock").read_text()))
        os.environ.update(XDG_CONFIG_HOME=directory, XDG_DATA_HOME=directory)
        config = configure(binary, work)
        with HTTPServer((LOOPBACK, 8090), Recorder) as stub:
            stub.hits = []
            thread = Thread(target=stub.serve_forever)
            thread.start()
            try:
                with subprocess.Popen([binary, "run", "--config", config]) as process:
                    try:
                        exercise(process, stub.hits)
                    finally:
                        process.terminate()
            finally:
                stub.shutdown()
                thread.join()


if __name__ == "__main__":
    main()
