"""The picture origin's admin API over HTTP on connected socket pairs."""

import json
import secrets
import socket
import traceback
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socketserver import ThreadingMixIn
from unittest.mock import patch
from urllib.error import URLError
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer

import pytest

from services.broker.origin import OriginAdmin, OriginError
from services.picture.server import PictureApp
from tests.picture.wsgi import request

ASSET = "fixture-asset-00000001"
TOKEN = secrets.token_urlsafe()


class _Quiet(WSGIRequestHandler):
    def log_message(self, *args):
        pass


class _Threaded(ThreadingMixIn, WSGIServer):
    daemon_threads = True


@contextmanager
def serving(handler, app=None):
    """Run the HTTP handlers without opening a listening port."""
    address = ("127.0.0.1", 8090)
    cls = ThreadingHTTPServer if app is None else _Threaded
    with cls(address, handler, bind_and_activate=False) as server:
        server.server_name, server.server_port = address
        if app is not None:
            server.setup_environ()
            server.set_app(app)

        def connect(connection):
            assert (connection.host, connection.port) == address
            connection.sock, peer = socket.socketpair()
            connection.sock.settimeout(connection.timeout)
            server.process_request(peer, address)

        with patch("http.client.HTTPConnection.connect", connect):
            yield "http://127.0.0.1:8090"


@pytest.fixture
def origin(tmp_path, monkeypatch):
    monkeypatch.setenv("PICTURE_ADMIN_TOKEN", TOKEN)
    app = PictureApp(tmp_path)
    app.put(ASSET, b"picture bytes")
    with serving(_Quiet, app) as url:
        yield app, url


def picture_status(app, url):
    import urllib.error
    import urllib.request

    req = urllib.request.Request(f"{url}/p/{ASSET}", headers={"X-Helper-Id": "helper-a"})
    try:
        with urllib.request.urlopen(req, timeout=5) as got:
            return got.status
    except urllib.error.HTTPError as error:
        return error.code


def test_takeback_closes_new_requests_and_keeps_bytes(origin):
    app, url = origin
    admin = OriginAdmin(url, TOKEN)
    assert picture_status(app, url) == 200
    admin.takeback(ASSET)
    assert picture_status(app, url) == 410
    assert app._path(ASSET).exists()


def test_purge_deletes_bytes_and_is_idempotent(origin):
    app, url = origin
    admin = OriginAdmin(url, TOKEN)
    admin.takeback(ASSET)
    admin.purge(ASSET)
    assert not app._path(ASSET).exists()
    admin.purge(ASSET)  # a resumed take-back purges again
    assert picture_status(app, url) == 410


def test_counters_are_read(origin):
    app, url = origin
    request(app, f"/p/{ASSET}", helper="helper-a")
    got = OriginAdmin(url, TOKEN).counters(ASSET)
    assert got["chunk_size"] == app.chunk_size
    assert got["delay"] == app.delay
    assert got["max_transfer_seconds"] == app.max_transfer_seconds
    assert got["helpers"]["helper-a"] == {
        "requests": 1,
        "bytes_sent": len(b"picture bytes"),
        "completed": 1,
        "closed_client": 0,
        "closed_server": 0,
        "closed_first": "none",
        "closed_ms": 0,
    }


def test_wrong_token_is_an_error_with_the_status(origin):
    _, url = origin
    with pytest.raises(OriginError, match="takeback: HTTP 401"):
        OriginAdmin(url, secrets.token_urlsafe()).takeback(ASSET)


def test_unknown_asset_is_an_error(origin):
    _, url = origin
    with pytest.raises(OriginError, match="purge: HTTP 404"):
        OriginAdmin(url, TOKEN).purge("fixture-asset-00000009")


@pytest.mark.parametrize("asset", ["", "short", "../etc", "a/b" + "x" * 30, "x" * 101, "é" * 30])
def test_bad_asset_id_never_reaches_the_network(asset):
    admin = OriginAdmin("http://127.0.0.1:9", TOKEN)
    with pytest.raises(ValueError, match="asset id"):
        admin.takeback(asset)


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com",
        "http://10.0.0.5:8090",
        "ftp://127.0.0.1",
        "http://127.0.0.1:8090/admin",
        "https://user:pw@example.com",
        "",
    ],
)
def test_token_only_travels_to_loopback_or_https(url):
    with pytest.raises(ValueError):
        OriginAdmin(url, TOKEN)


@pytest.mark.parametrize("url", ["http://127.0.0.1:8090", "http://[::1]:8090", "https://o.example"])
def test_allowed_base_urls(url):
    assert OriginAdmin(url, TOKEN).base_url == url


def test_empty_token_is_refused():
    with pytest.raises(ValueError, match="token"):
        OriginAdmin("http://127.0.0.1:8090", "")


def test_token_is_not_in_repr():
    assert TOKEN not in repr(OriginAdmin("http://127.0.0.1:8090", TOKEN))


@pytest.mark.parametrize("bad", ["\n", " ", "é"])
def test_malformed_token_is_refused_without_disclosure(bad):
    left, right = secrets.token_hex(8), secrets.token_hex(8)
    with pytest.raises(ValueError) as caught:
        OriginAdmin("http://127.0.0.1:8090", left + bad + right)
    error = caught.value
    assert str(error) == "Invalid origin admin token."
    for text in (str(error), repr(error), "".join(traceback.format_exception(error))):
        leaked = left in text or right in text
        assert not leaked


@pytest.mark.parametrize("length", [15, 513])
def test_token_outside_length_limits(length):
    with pytest.raises(ValueError, match="token"):
        OriginAdmin("http://127.0.0.1:8090", "a" * length)


@pytest.mark.parametrize("length", [16, 512])
def test_token_at_length_limits(length):
    OriginAdmin("http://127.0.0.1:8090", "Az9._~+/=-".ljust(length, "a"))


class _Redirect(BaseHTTPRequestHandler):
    seen: list[str] = []

    def do_POST(self):
        _Redirect.seen.append(self.headers.get("Authorization", ""))
        self.send_response(307)
        self.send_header("Location", "http://127.0.0.1:9/elsewhere")
        self.end_headers()

    def do_GET(self):
        _Redirect.seen.append(self.headers.get("Authorization", ""))
        self.send_response(302)
        self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/followed")
        self.end_headers()

    def log_message(self, *args):
        pass


def test_redirect_is_never_followed():
    _Redirect.seen.clear()
    with serving(_Redirect) as url:
        admin = OriginAdmin(url, TOKEN)
        with pytest.raises(OriginError, match="takeback: HTTP 307"):
            admin.takeback(ASSET)
    assert _Redirect.seen == [f"Bearer {TOKEN}"]


def test_get_redirect_is_never_followed():
    # urllib follows a 302 on GET by default; the second request would carry the token.
    _Redirect.seen.clear()
    with serving(_Redirect) as url:
        admin = OriginAdmin(url, TOKEN)
        with pytest.raises(OriginError, match="counters: HTTP 302"):
            admin.counters(ASSET)
    assert _Redirect.seen == [f"Bearer {TOKEN}"]


def test_proxy_settings_are_ignored(origin, monkeypatch):
    # A default ProxyHandler reads the environment when the opener is built, and would
    # send the request (and the token) to the proxy on port 9.
    import urllib.request

    from services.broker import origin as module

    _, url = origin
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.delenv("NO_PROXY", raising=False)
    with module._build_opener().open(urllib.request.Request(f"{url}/health"), timeout=5) as got:
        assert got.status == 200


def test_unreachable_origin_is_an_error():
    with (
        patch("socket.create_connection", side_effect=ConnectionRefusedError),
        pytest.raises(OriginError, match="takeback: unreachable"),
    ):
        OriginAdmin("http://127.0.0.1:9", TOKEN, timeout=2).takeback(ASSET)


@pytest.mark.parametrize("budget", [0, -1])
def test_expired_budget_never_opens_a_connection(budget):
    admin = OriginAdmin("http://127.0.0.1:8090", TOKEN)
    with patch("services.broker.origin._OPENER.open") as send:
        with pytest.raises(TimeoutError, match="^purge: no time left$") as caught:
            admin.purge(ASSET, timeout=budget)
        send.assert_not_called()
    assert isinstance(caught.value, OriginError)


@pytest.mark.parametrize("error", [TimeoutError(), URLError(TimeoutError())])
def test_socket_timeout_follows_purge_timeout_path(error):
    admin = OriginAdmin("http://127.0.0.1:8090", TOKEN)
    with patch("services.broker.origin._OPENER.open", side_effect=error) as send:
        with pytest.raises(TimeoutError, match="^purge: timed out$") as caught:
            admin.purge(ASSET, timeout=0.0005)
        assert send.call_args.kwargs["timeout"] == 0.0005
    assert isinstance(caught.value, OriginError)


def test_from_env(monkeypatch):
    monkeypatch.setenv("SAY_UNCHEESE_PICTURE_ADMIN", "http://127.0.0.1:8090/")
    monkeypatch.setenv("PICTURE_ADMIN_TOKEN", TOKEN)
    admin = OriginAdmin.from_env()
    assert admin.base_url == "http://127.0.0.1:8090"


def test_from_env_requires_both(monkeypatch):
    monkeypatch.delenv("SAY_UNCHEESE_PICTURE_ADMIN", raising=False)
    monkeypatch.setenv("PICTURE_ADMIN_TOKEN", TOKEN)
    with pytest.raises(ValueError, match="SAY_UNCHEESE_PICTURE_ADMIN"):
        OriginAdmin.from_env()


class _Raw(BaseHTTPRequestHandler):
    """Answers every request with the class's raw bytes, then closes."""

    reply = b""

    def handle(self):
        self.rfile.readline()
        while self.rfile.readline() not in (b"\r\n", b"\n", b""):
            pass
        self.wfile.write(type(self).reply)


@contextmanager
def raw_reply(reply: bytes):
    handler = type("_Reply", (_Raw,), {"reply": reply})
    with serving(handler) as url:
        yield OriginAdmin(url, TOKEN, timeout=5)


def ok(body: bytes) -> bytes:
    return b"HTTP/1.0 200 OK\r\nContent-Length: %d\r\n\r\n" % len(body) + body


@pytest.mark.parametrize("action", ["takeback", "purge", "counters"])
@pytest.mark.parametrize(
    ("reply", "message"),
    [
        (b"HTTP/1.0 302 Found\r\nLocation: http://[bad\r\n\r\n", "bad response (ValueError)"),
        (b"HTTP/1.0 200 OK\r\nContent-Length: 3\r\n\r\n{}", "short response"),
        (b"HTTP/1.0 202 Accepted\r\nContent-Length: 2\r\n\r\n{}", "HTTP 202"),
    ],
    ids=["bad-location", "short", "accepted"],
)
def test_invalid_admin_response(action, reply, message):
    with raw_reply(reply) as admin:
        with pytest.raises(OriginError) as caught:
            getattr(admin, action)(ASSET)
    assert str(caught.value) == f"{action}: {message}"


@pytest.mark.parametrize(
    "change", [{"closed_client": -1}, {"completed": True}, {"closed_first": []}]
)
def test_bad_counter_row(origin, change):
    app, url = origin
    request(app, f"/p/{ASSET}", helper="helper-a")
    admin = OriginAdmin(url, TOKEN)
    data = admin.counters(ASSET)
    data["helpers"]["helper-a"].update(change)
    with raw_reply(ok(json.dumps(data).encode())) as reader:
        with pytest.raises(OriginError, match="^counters: unexpected shape$"):
            reader.counters(ASSET)


@pytest.mark.parametrize("body", [b"[]", b"{}", b'{"chunk_size":1,"delay":0,"helpers":{}}'])
def test_bad_counter_report(body):
    with raw_reply(ok(body)) as admin:
        with pytest.raises(OriginError, match="^counters: unexpected shape$"):
            admin.counters(ASSET)


def test_a_garbled_reply_is_an_origin_error_without_its_content():
    with raw_reply(b"garbage-from-peer\r\n") as admin:
        with pytest.raises(OriginError, match="takeback: bad response") as caught:
            admin.takeback(ASSET)
    assert "garbage-from-peer" not in str(caught.value)


@pytest.mark.parametrize(
    ("body", "error"), [(b"\xff", "UnicodeDecodeError"), (b"not json", "JSONDecodeError")]
)
def test_counters_that_are_not_json_are_an_origin_error(body, error):
    with raw_reply(ok(body)) as admin:
        with pytest.raises(OriginError) as caught:
            admin.counters(ASSET)
    assert str(caught.value) == f"counters: bad response ({error})"


def test_one_card_reader_uses_admin_errors(monkeypatch):
    from tests.live.test_one_card import counters

    monkeypatch.setenv("PICTURE_ADMIN_TOKEN", TOKEN)
    with raw_reply(ok(b"not json")) as admin:
        read = counters({"admin": admin.base_url})
        with pytest.raises(OriginError, match="JSONDecodeError"):
            read(ASSET)


def test_an_oversize_reply_is_an_origin_error():
    with raw_reply(ok(b"{" + b" " * (1024 * 1024) + b"}")) as admin:
        with pytest.raises(OriginError, match="counters: response too large"):
            admin.counters(ASSET)


@pytest.mark.parametrize("url", ["http://127.0.0.1:abc", "http://127.0.0.1:99999"])
def test_a_bad_port_is_refused_when_configured(url):
    with pytest.raises(ValueError):
        OriginAdmin(url, TOKEN)
