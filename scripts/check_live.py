"""Check the release and health served by the public pictures host."""

import argparse
import re
import sys
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from urllib.parse import urlsplit


def main(argv):
    if argv == ["--selftest"]:
        return selftest()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base")
    parser.add_argument("--sha", required=True)
    args = parser.parse_args(argv)
    if not re.fullmatch("[0-9a-f]{40}", args.sha):
        print("Expected a full commit SHA", file=sys.stderr)
        return 1
    path = "base URL"
    try:
        url = urlsplit(args.base)
        if url.scheme not in {"http", "https"} or not url.hostname or url.query or url.fragment:
            raise ValueError("expected an HTTP or HTTPS base URL")
        client = HTTPSConnection if url.scheme == "https" else HTTPConnection
        for path, expected in [("/version", args.sha), ("/health", "ok")]:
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
        print(f"check_live: {path} failed: {exc}", file=sys.stderr)
        return 1
    print(f"check_live: {args.sha} healthy")
    return 0


def selftest():
    """Run the HTTP client against an in-memory worker without binding a port."""
    import io
    from contextlib import redirect_stderr, redirect_stdout
    from unittest.mock import Mock, patch

    sha = "a" * 40
    base = "http://127.0.0.1:8090/"

    def exercise(label, version, health, error, *, missing=0):
        paths = []

        def connect(*args, **kwargs):
            if version is None:
                raise ConnectionRefusedError("connection refused")
            sock = Mock()

            def send(data):
                method, path, _ = data.split(b"\r\n")[0].decode().split()
                assert method == "GET"
                paths.append(path)
                body = {"/version": version, "/health": health}[path]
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
            result = main([base, "--sha", sha])
        if result != int(bool(error)) or error not in output.getvalue():
            raise AssertionError(f"{label}: unexpected result {result} {output.getvalue()}")
        if not error and paths != ["/version", "/health"]:
            raise AssertionError(f"wrong requests: {paths}")
        print(f"selftest: {label} returned {result} as expected")

    exercise("right SHA", sha, "ok", "")
    exercise("wrong SHA", "b" * 40, "ok", "/version")
    exercise("bad health", sha, "down", "/health")
    exercise("dead port", None, None, "connection refused")
    exercise("truncated reply", sha, "ok", "/version", missing=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
