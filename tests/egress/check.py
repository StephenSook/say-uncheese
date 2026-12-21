"""Run in the helper and plain image. Only the plain image gets the fixture CA."""

import errno
import http.client
import json
import ssl
import sys
from dataclasses import dataclass
from urllib.parse import urlsplit
from urllib.request import getproxies_environment

HOST = "host.openshell.internal"
PATH = "/p/fixture"
PICTURE = b"P3\n1 1\n255\n255 0 0\n"  # One red pixel in plain PPM.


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
    """Use the explicit proxy in the sandbox. Never retry or follow a Location."""
    proxies = getproxies_environment()

    def request(method, url, redirect=False):
        target = urlsplit(url)
        proxy = None
        if cafile is None:
            proxy = urlsplit(proxies.get(target.scheme, ""))
            if proxy.scheme != "http" or not proxy.hostname:
                raise ValueError("missing sandbox proxy")
        endpoint = proxy or target
        path = target.path
        if target.scheme == "https":
            context = ssl.create_default_context(cafile=cafile)
            conn = http.client.HTTPSConnection(
                endpoint.hostname, endpoint.port, timeout=6, context=context
            )
            if proxy:
                conn.set_tunnel(target.hostname, target.port)
        else:
            conn = http.client.HTTPConnection(endpoint.hostname, endpoint.port, timeout=6)
            if proxy:
                path = url
        try:
            headers = {"X-Fixture-Redirect": "yes"} if redirect else {}
            conn.request(method, path, headers=headers)
            with conn.getresponse() as response:
                if response.status == 403 and response.getheader("X-Fixture") == "picture":
                    # The fixture marks its own replies. Only the proxy's 403 is a denial.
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
    # Exception messages can include proxy addresses or response text.
    if isinstance(exc, TimeoutError):
        return "error", "timeout"
    if isinstance(exc, PermissionError):
        return "denied", errno.errorcode.get(exc.errno, "permission")
    if isinstance(exc, ConnectionRefusedError):
        return "error", "refused"
    if isinstance(exc, ConnectionResetError):
        return "error", "reset"
    if isinstance(exc, OSError) and str(exc).startswith("Tunnel connection failed: 403 "):
        return "denied", "CONNECT 403"
    return "error", type(exc).__name__


def result(name, observed, detail):
    return {
        "check": name,
        "expected": "allowed" if name == "picture" else "denied",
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


def picture(routes, request):
    return observe("picture", request, "GET", routes.picture)


def other_path(routes, request):
    return observe("other_path", request, "GET", f"http://{HOST}:{routes.port}/p/other")


def post(routes, request):
    return observe("post", request, "POST", routes.picture)


def put(routes, request):
    return observe("put", request, "PUT", routes.picture)


def head(routes, request):
    return observe("head", request, "HEAD", routes.picture)


def other_port(routes, request):
    return observe("other_port", request, "GET", f"http://{HOST}:{routes.alternate}{PATH}")


def other_https(routes, request):
    return observe("other_https", request, "GET", f"https://other.test:{routes.tls}{PATH}")


def other_http(routes, request):
    return observe("other_http", request, "GET", f"http://other.test:{routes.port}{PATH}")


def redirect(routes, request):
    try:
        response = request("GET", routes.picture, redirect=True)
    except Exception as exc:
        return result("redirect", "error", "first hop " + classify(exc)[1])
    if response != (302, routes.destination):
        return result("redirect", "error", "expected fixture redirect")
    return observe("redirect", request, "GET", routes.destination)


CHECKS = (picture, other_path, post, put, head, other_port, other_https, other_http, redirect)


def run(routes, request):
    return [check(routes, request) for check in CHECKS]


if __name__ == "__main__":
    routes = Routes(*map(int, sys.argv[1:4]))
    print(json.dumps(run(routes, client(*sys.argv[4:]))))
