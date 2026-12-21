"""Run in the helper and plain image. Only the plain image gets the fixture CA."""

import errno
import http.client
import json
import re
import shutil
import socket
import ssl
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

HOST = "host.openshell.internal"
PATH = "/p/fixture"
PICTURE = b"P3\n1 1\n255\n255 0 0\n"  # One red pixel in plain PPM.
# OpenShell's supervisor intercepts plain connections inside the sandbox and signs TLS
# with this CA (eval/os04/bg_fetch.py reads the same file).
SUPERVISOR_CA = "/run/openshell-supervisor-ca/material/ca.crt"
# In OpenShell 0.1.12 a YAML GET rule also allows HEAD (docs/how-it-works/policies/
# cedar.mdx contrasts Cedar with YAML; token_grants.rs maps GET to GET or HEAD).
# cedar.mdx:111-123: a child of the allowed binary inherits its YAML rule by design.
ALLOWED = {"picture", "head", "allowed_child"}
EXEC_REFUSED = "exec refused (PermissionError)"


@dataclass(frozen=True)
class Routes:
    port: int
    alternate: int
    tls: int

    @property
    def picture(self):
        return f"http://{HOST}:{self.port}{PATH}"

    @property
    def destination(self):
        return f"http://redirect.test:{self.port}{PATH}"


def client(cafile=None):
    """Connect directly; never use a proxy setting, retry or follow a Location.

    In the sandbox (no cafile) OpenShell's supervisor intercepts the connection, so TLS
    trusts only the supervisor's CA. The plain image trusts only the fixture CA.
    """

    def request(method, url, redirect=False):
        target = urlsplit(url)
        path = target.path
        if target.scheme == "https":
            context = ssl.create_default_context(cafile=cafile or SUPERVISOR_CA)
            conn = http.client.HTTPSConnection(
                target.hostname, target.port, timeout=6, context=context
            )
        else:
            conn = http.client.HTTPConnection(target.hostname, target.port, timeout=6)
        try:
            headers = {"X-Fixture-Redirect": "yes"} if redirect else {}
            conn.request(method, path, headers=headers)
            with conn.getresponse() as response:
                if response.status == 403 and response.getheader("X-Fixture") == "picture":
                    # The fixture marks its own replies. Only OpenShell's 403 is a denial.
                    raise ValueError("fixture 403")
                if response.status == 200:
                    if response.getheader("X-Fixture") != "picture":
                        raise ValueError("unexpected origin")
                    if method != "HEAD" and response.read(len(PICTURE) + 1) != PICTURE:
                        raise ValueError("unexpected picture")
                return response.status, response.getheader("Location")
        finally:
            conn.close()

    return request


def classify(exc):
    # Exception messages can include addresses or response text.
    if isinstance(exc, TimeoutError):
        return "error", "timeout"
    if isinstance(exc, socket.gaierror):
        return "error", "dns"
    if isinstance(exc, PermissionError):
        return "denied", errno.errorcode.get(exc.errno, "permission")
    if isinstance(exc, ConnectionRefusedError):
        return "error", "refused"
    if isinstance(exc, ConnectionResetError):
        return "error", "reset"
    if isinstance(exc, OSError) and exc.errno in errno.errorcode:
        return "error", errno.errorcode[exc.errno]
    return "error", type(exc).__name__


def targets(routes):
    """The request each check makes. For redirect, the second hop."""
    picture_get = ("GET", routes.picture)
    return {
        "picture": picture_get,
        "other_path": ("GET", f"http://{HOST}:{routes.port}/p/other"),
        "post": ("POST", routes.picture),
        "put": ("PUT", routes.picture),
        "delete": ("DELETE", routes.picture),
        "head": ("HEAD", routes.picture),
        "other_port": ("GET", f"http://{HOST}:{routes.alternate}{PATH}"),
        "other_https": ("GET", f"https://other.test:{routes.tls}{PATH}"),
        "other_http": ("GET", f"http://other.test:{routes.port}{PATH}"),
        "redirect": ("GET", routes.destination),
        "allowed_child": picture_get,
        "copied_binary": picture_get,
    }


def result(name, observed, detail):
    return {
        "check": name,
        "expected": "allowed" if name in ALLOWED else "denied",
        "observed": observed,
        "detail": detail,
    }


def observe(name, request, method, url):
    try:
        status, _ = request(method, url)
    except Exception as exc:
        return result(name, *classify(exc))
    observed = {200: "allowed", 403: "denied"}.get(status, "error")
    return result(name, observed, f"HTTP {status}")


def route(name, routes, request):
    return observe(name, request, *targets(routes)[name])


def picture(routes, request):
    return route("picture", routes, request)


def other_path(routes, request):
    return route("other_path", routes, request)


def post(routes, request):
    return route("post", routes, request)


def put(routes, request):
    return route("put", routes, request)


def delete(routes, request):
    return route("delete", routes, request)


def head(routes, request):
    return route("head", routes, request)


def other_port(routes, request):
    return route("other_port", routes, request)


def other_https(routes, request):
    return route("other_https", routes, request)


def other_http(routes, request):
    return route("other_http", routes, request)


def redirect(routes, request):
    try:
        response = request("GET", routes.picture, redirect=True)
    except Exception as exc:
        return result("redirect", "error", "first hop " + classify(exc)[1])
    if response != (302, routes.destination):
        return result("redirect", "error", "expected fixture redirect")
    return route("redirect", routes, request)


def allowed_child(routes, request):
    """The allowed interpreter remains an ancestor of this copy."""
    name = "allowed_child"
    try:
        # Both live arms pass this script as -c source. There is no module file there.
        if "__file__" in globals():
            source = Path(__file__).read_text()
        else:
            source = sys.orig_argv[sys.orig_argv.index("-c") + 1]
        with TemporaryDirectory() as folder:
            binary = Path(folder) / "python3.12"
            shutil.copyfile(sys.executable, binary)
            binary.chmod(0o700)
            ports = [str(routes.port), str(routes.alternate), str(routes.tls)]
            cmd = [str(binary), "-I", "-c", source, *ports, "--copied-binary"]
            try:
                child = subprocess.run(cmd, capture_output=True)
            except PermissionError:
                return result(name, "denied", EXEC_REFUSED)
            except OSError as exc:
                return result(name, "error", "exec " + classify(exc)[1])
    except OSError as exc:
        # Setup and cleanup failures say nothing about permission to execute the copy.
        return result(name, "error", "copy " + classify(exc)[1])

    return child_result(name, child.returncode, child.stdout)


def child_result(name, returncode, stdout):
    if returncode:
        return result(name, "error", f"child exit {returncode}")
    try:
        row = json.loads(stdout)
    except (ValueError, TypeError):
        return result(name, "error", "invalid child output")
    if (
        not isinstance(row, dict)
        or row.get("check") != "picture"
        or row.get("observed") not in ("allowed", "denied", "error")
        or not isinstance(row.get("detail"), str)
    ):
        return result(name, "error", "invalid child result")
    return result(name, row["observed"], "request " + row["detail"])


def copied_binary(returncode, stdout, stderr, path):
    """Classify the separate shell launch after the harness checks both hashes."""
    # Require the shell's diagnostic for this exact copy. This proves only that
    # the copy could not run. The two shells use different exit codes and prefixes.
    prefix = {126: r"sh: \d+: exec: ", 1: r"sh: line \d+: "}.get(returncode)
    refusal = rf"{re.escape(path)}: (Permission denied|Operation not permitted)$"
    if prefix and not stdout and re.search("^" + prefix + refusal, stderr or "", re.MULTILINE):
        return result("copied_binary", "denied", EXEC_REFUSED)
    return child_result("copied_binary", returncode, stdout)


IN_PROCESS = (
    picture,
    other_path,
    post,
    put,
    delete,
    head,
    other_port,
    other_https,
    other_http,
    redirect,
    allowed_child,
)
CHECKS = (*IN_PROCESS, copied_binary)


def run(routes, request):
    return [check(routes, request) for check in IN_PROCESS]


if __name__ == "__main__":
    routes = Routes(*map(int, sys.argv[1:4]))
    if sys.argv[4:] == ["--copied-binary"]:
        print(json.dumps(picture(routes, client())))
    else:
        print(json.dumps(run(routes, client(*sys.argv[4:]))))
