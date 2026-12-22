"""Compare a local picture rule with plain Docker on the same Linux runner."""

import hashlib
import ssl
import subprocess
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

import pytest

from tests.egress import check, harness

pytestmark = pytest.mark.live


class Origin(BaseHTTPRequestHandler):
    # Accept even the wrong methods and paths. Only the proxy should refuse them.
    def respond(self):
        if self.server.received is not None:
            headers = self.headers.get_all("Authorization", [])
            self.server.received.extend(
                [hashlib.sha256(h.encode("latin-1")).hexdigest() for h in headers] or [None]
            )
        redirect = (
            self.command == "GET"
            and self.path == check.PATH
            and self.headers.get("X-Fixture-Redirect") == "yes"
        )
        self.send_response(302 if redirect else 200)
        if redirect:
            self.send_header(
                "Location", f"http://redirect.test:{self.server.server_port}{check.PATH}"
            )
        self.send_header("X-Fixture", "picture")
        self.send_header("Content-Type", "image/x-portable-pixmap")
        self.send_header("Content-Length", "0" if redirect else str(len(check.PICTURE)))
        self.end_headers()
        if not redirect and self.command != "HEAD":
            self.wfile.write(check.PICTURE)

    do_GET = do_PUT = do_POST = do_DELETE = do_HEAD = respond

    def log_message(self, *args):
        pass


@contextmanager
def origin(tls=None, *, address=("127.0.0.1", 0), received=None):
    with ThreadingHTTPServer(address, Origin) as server:
        server.received = received
        if tls:
            server.socket = tls.wrap_socket(server.socket, server_side=True)
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join()


def control_tls(cert):
    # Only the public certificate goes to the plain container.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    with TemporaryDirectory() as private:
        key = Path(private) / "fixture.key"
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "ec",
                "-pkeyopt",
                "ec_paramgen_curve:P-256",
                "-nodes",
                "-days",
                "1",
                "-subj",
                "/CN=other.test",
                "-addext",
                f"subjectAltName=DNS:other.test,DNS:{check.API_HOST}",
                "-keyout",
                key,
                "-out",
                cert,
            ],
            check=True,
            capture_output=True,
            timeout=15,
        )
        context.load_cert_chain(cert, key)
    cert.chmod(0o644)
    return context


@pytest.fixture(scope="module")
def comparison(tmp_path_factory):
    folder = tmp_path_factory.mktemp("egress")
    cert = folder / "fixture.crt"
    source = Path(check.__file__).read_text()
    with harness.record() as report:
        tls = control_tls(cert)
        with origin() as port, origin() as alternate, origin(tls) as https:
            routes = check.Routes(port, alternate, https)
            args = [str(port), str(alternate), str(https)]
            report["fixture"] = routes.picture
            report["control"] = harness.control(
                source,
                [*args, "/fixture.crt"],
                [
                    "--network",
                    "host",
                    "--add-host",
                    f"{check.HOST}:127.0.0.1",
                    "--add-host",
                    "other.test:127.0.0.1",
                    "--add-host",
                    f"{check.API_HOST}:127.0.0.1",
                    "--add-host",
                    "redirect.test:127.0.0.1",
                    "-v",
                    f"{cert}:/fixture.crt:ro",
                ],
            )
            harness.sandbox(report, "su-egress", source, harness.policy(folder, routes), args)
            report.update(harness.compare(report["sandbox"], report["control"]))
            report["unexplained"] = harness.explain(report["sandbox"], report["openshell"], routes)
    return report


@pytest.fixture(scope="module")
def socket_comparison():
    source = Path(check.__file__).read_text()
    args = ["--sockets", harness.ssh_target()]
    with harness.record("-sockets") as report:
        report["control"] = harness.plain(source, args, ("--network", "host"))
        # The shipped helper policy, unchanged. This run adds no fixture route.
        harness.sandbox(report, "su-egress-sockets", source, harness.BASE, args, copy=False)
        report.update(
            harness.compare_sockets(report["sandbox"], report["control"], report["openshell"])
        )
    return report


def test_sandbox_refuses_every_socket_route(socket_comparison):
    assert not socket_comparison["mismatches"], socket_comparison["mismatches"]


def test_plain_image_reaches_each_socket_route(socket_comparison):
    assert not socket_comparison["control_failures"], socket_comparison["control_failures"]


def test_helper_routes(comparison):
    assert not comparison["mismatches"], comparison["mismatches"]


def test_plain_image_reaches_each_route(comparison):
    assert not comparison["unconfirmed"], comparison["unconfirmed"]


def test_openshell_logged_each_sandbox_verdict(comparison):
    # A client error alone cannot say which layer refused a route; OpenShell's log can.
    assert not comparison["unexplained"], comparison["unexplained"]
