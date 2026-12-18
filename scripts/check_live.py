"""Check the release and health served by each public host."""

import argparse
import re
import sys
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from urllib.parse import urlsplit


def main(argv):
    if argv == ["--selftest"]:
        return selftest()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bases", nargs="+")
    parser.add_argument("--sha", required=True)
    args = parser.parse_args(argv)
    if not re.fullmatch("[0-9a-f]{40}", args.sha):
        print("Expected a full commit SHA", file=sys.stderr)
        return 1
    failed = False
    for base in args.bases:
        if not check(base, args.sha):
            failed = True
    return int(failed)


def check(base, sha):
    path = "base URL"
    host = "unknown host"
    try:
        url = urlsplit(base)
        if url.scheme not in {"http", "https"} or not url.hostname or url.query or url.fragment:
            raise ValueError("expected an HTTP or HTTPS base URL")
        host = url.hostname
        client = HTTPSConnection if url.scheme == "https" else HTTPConnection
        for path, expected in [("/version", sha), ("/health", "ok")]:
            conn = client(url.hostname, url.port, timeout=5)
            try:
                conn.request("GET", url.path.rstrip("/") + path)
                with conn.getresponse() as response:
                    if response.status != 200:
                        raise ValueError(f"HTTP {response.status}")
                    body = response.read(len(expected) + 2)
                    if response.length or body.removesuffix(b"\n") != expected.encode():
                        raise ValueError(f"response does not match {expected}")
            finally:
                conn.close()
    except (ValueError, OSError, HTTPException) as exc:
        print(f"check_live: {host} {path} failed: {exc}", file=sys.stderr)
        return False
    print(f"check_live: {host} {sha} healthy")
    return True


def selftest():
    """Run the HTTP client against an in-memory worker without binding a port."""
    import io
    from contextlib import redirect_stderr, redirect_stdout
    from unittest.mock import Mock, patch

    sha = "a" * 40
    bases = ["http://pictures.invalid/", "http://backgrounds.invalid"]

    def exercise(label, version, health, error, *, missing=0, both=False, target=0):
        paths = []
        urls = bases if both else bases[:1]
        host = urlsplit(urls[target]).hostname

        def connect(address, *args, **kwargs):
            current = address[0]
            if current == host and version is None:
                raise ConnectionRefusedError("connection refused")
            sock = Mock()

            def send(data):
                method, path, _ = data.split(b"\r\n")[0].decode().split()
                assert method == "GET"
                paths.append((current, path))
                replies = (version, health) if current == host else (sha, "ok")
                body = {"/version": replies[0], "/health": replies[1]}[path]
                size = len(body) + missing
                reply = f"HTTP/1.0 200 OK\r\nContent-Length: {size}\r\n\r\n{body}"
                sock.makefile.return_value = io.BytesIO(reply.encode())

            sock.sendall.side_effect = send
            return sock

        output = io.StringIO()
        with (
            patch("socket.create_connection", connect),
            redirect_stderr(output),
            redirect_stdout(output),
        ):
            result = main([*urls, "--sha", sha])
        if result != int(bool(error)) or error not in output.getvalue():
            raise AssertionError(f"{label}: unexpected result {result} {output.getvalue()}")
        expected = [
            (urlsplit(url).hostname, path) for url in urls for path in ("/version", "/health")
        ]
        if (not error or both) and paths != expected:
            raise AssertionError(f"wrong requests: {paths}")
        if both and error and host not in output.getvalue():
            raise AssertionError(f"missing failed host: {output.getvalue()}")
        print(f"selftest: {label} returned {result} as expected")

    exercise("right SHA", sha, "ok", "")
    exercise("wrong SHA", "b" * 40, "ok", "/version")
    exercise("bad health", sha, "down", "/health")
    exercise("dead port", None, None, "connection refused")
    exercise("truncated reply", sha, "ok", "/version", missing=1)
    exercise("both hosts", sha, "ok", "", both=True)
    exercise("first host unhealthy", sha, "down", "/health", both=True)
    exercise("second host unhealthy", sha, "down", "/health", both=True, target=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
