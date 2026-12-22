"""Call the WSGI app with real sessions and an in-memory workshop service."""

import json
import secrets
import socket
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from http.client import HTTPConnection
from io import BytesIO
from queue import Queue
from socketserver import ThreadingMixIn
from threading import Barrier, Event
from unittest.mock import Mock, patch
from wsgiref.simple_server import make_server

import pytest

from services.api.events import EventLog
from services.api.session import Sessions
from tests.api.test_images import PNG
from tests.api.test_openapi import SENDER_CASES, contract, matches_sender_schema

ROOT = "/v1/workshops"
ORIGIN = "https://page.invalid:8443"
PRIVATE = [
    ("POST", "/picture"),
    ("POST", "/grant"),
    ("POST", "/approve"),
    ("POST", "/takeback"),
    ("GET", "/events"),
    ("GET", "/receipt"),
    ("GET", "/cards/one"),
]


class Fake:
    def __init__(self):
        self.senders = {}
        self.logs = {}
        self.pictures = {}
        self.granted = set()

    def create(self, workshop_id, sender_name, *, remaining=None):
        self.senders[workshop_id] = sender_name
        self.logs[workshop_id] = EventLog()

    def put_picture(self, workshop_id, png):
        self.pictures[workshop_id] = png
        return "asset"

    def grant(self, workshop_id):
        from services.api.service import WrongState

        if workshop_id not in self.pictures:
            raise WrongState
        self.granted.add(workshop_id)
        return {"granted": True}

    def take_back(self, workshop_id):
        from services.api.service import WrongState

        if workshop_id not in self.granted:
            raise WrongState
        self.granted.remove(workshop_id)
        return {"rebuilt": True}

    def card(self, workshop_id, card_id):
        if card_id == "one" and workshop_id in self.granted:
            return PNG
        return None

    def receipt(self, workshop_id):
        return {"sender_name": self.senders[workshop_id]}

    def events(self, workshop_id):
        return self.logs[workshop_id]

    def status(self):
        return {"ready": True}

    def numbers(self):
        return {"made": 0}


@pytest.fixture
def app():
    from services.api.app import ApiApp

    return ApiApp(Fake(), Sessions(secrets.token_bytes(32)), ORIGIN)


def call(app, method, path, status=200, *, auth=None, body=b"", **kwargs):
    path, _, query = path.partition("?")
    env = {
        "REQUEST_METHOD": method,
        "PATH_INFO": path,
        "QUERY_STRING": query,
        "CONTENT_LENGTH": str(len(body)),
        "CONTENT_TYPE": "application/json",
        "wsgi.input": BytesIO(body),
        **kwargs,
    }
    if auth:
        env["HTTP_AUTHORIZATION"] = auth
    response = []
    stream = app(
        {k: v for k, v in env.items() if v is not None},
        lambda line, fields: response.append((int(line.split()[0]), dict(fields))),
    )
    [(code, headers)] = response
    assert code == status
    assert headers["Cache-Control"] == "private, no-store"
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert "Access-Control-Allow-Credentials" not in headers
    if headers.get("Content-Type") == "application/x-ndjson":
        assert "Content-Length" not in headers
        return headers, stream
    raw = b"".join(stream)
    if status == 204:
        assert raw == b""
        return headers, None
    assert int(headers["Content-Length"]) == len(raw)
    if headers["Content-Type"] == "image/png":
        assert status == 200
        return headers, raw
    assert headers["Content-Type"] == "application/json"
    data = json.loads(raw)
    if status >= 400:
        assert set(data) == {"error", "fix"}
        assert data["error"] and data["fix"].endswith(".")
    return headers, data


def workshop(app, **fields):
    _, data = call(app, "POST", ROOT, 201, body=json.dumps(fields).encode())
    assert sorted(data) == ["token", "workshop_id"]
    return ROOT + "/" + data["workshop_id"], "Bearer " + data["token"]


def test_routes():
    from services.api.routes import API_ROUTES

    expected = {
        ("POST", ROOT, None),
        ("POST", "/v1/owner/workshops", "owner_token"),
        ("POST", ROOT + "/{id}/photo", "owner"),
        ("GET", "/health", None),
        ("GET", "/status.json", None),
        ("GET", "/numbers.json", None),
    }
    for method, suffix in PRIVATE:
        need = "takeback" if suffix == "/takeback" else "visitor"
        expected.add((method, ROOT + "/{id}" + suffix.replace("/one", "/{card}"), need))
    assert len(API_ROUTES) == len(expected)
    assert {(r.method, r.path, r.need) for r in API_ROUTES} == expected


def test_public(app):
    for path, result in [
        ("/health", {"ok": True}),
        ("/status.json", {"ready": True}),
        ("/numbers.json", {"made": 0}),
    ]:
        assert call(app, "GET", path)[1] == result
    call(app, "GET", "/statusXjson", 404)
    assert call(app, "GET", ROOT, 405)[0]["Allow"] == "POST"


@pytest.mark.parametrize("method,suffix", PRIVATE)
def test_all_private_routes_check_before_access(app, method, suffix):
    base, auth = workshop(app)
    _, other = workshop(app)
    app.service = Mock(spec=Fake)
    for supplied, code, reason in [
        (None, 401, "Invalid session"),
        ("Basic x", 401, "Invalid session"),
        (other, 403, "Access denied"),
    ]:
        _, error = call(app, method, base + suffix, code, auth=supplied)
        assert error["error"] == reason
    app.sessions.close(base.split("/")[-1])
    call(app, method, base + suffix, 401, auth=auth)
    assert not app.service.mock_calls


@pytest.mark.parametrize(
    "sender", ["$(rm -rf ~)", "`id`", "{{7*7}}", "<script>", "  snow  ", "❄" * 40]
)
def test_sender_is_plain_data(app, sender):
    base, auth = workshop(app, sender_name=sender)
    _, receipt = call(app, "GET", base + "/receipt", auth=auth)
    assert receipt["sender_name"].encode() == sender.encode()


@pytest.mark.parametrize("name,valid", SENDER_CASES)
def test_sender_contract(app, name, valid):
    body = json.dumps({"sender_name": name}).encode()
    call(app, "POST", ROOT, 201 if valid else 400, body=body)
    assert bool(app.service.senders) == matches_sender_schema(name)


@pytest.mark.parametrize(
    "sender", ["a\u202eb", "x\0", "\tname", "x\n", "", " ", "a" * 41, False, None]
)
def test_invalid_sender(app, sender):
    body = json.dumps({"sender_name": sender}).encode()
    assert call(app, "POST", ROOT, 400, body=body)[1]["error"] == "sender_name"
    assert not app.service.senders


@pytest.mark.parametrize(
    "body",
    [b"[", b"[]", b"\xff", b'{"other":1}', b"[" * 2000, b'{"sender_name":"x","sender_name":"y"}'],
)
def test_invalid_body(app, body):
    call(app, "POST", ROOT, 400, body=body)
    assert not app.service.senders


@pytest.mark.parametrize(
    "suffix,limit", [("", 16384), ("/grant", 16384), ("/takeback", 16384), ("/picture", 2097152)]
)
def test_refuse_before_read(app, suffix, limit):
    base, auth = workshop(app)
    path = base + suffix if suffix else ROOT
    stream = Mock()
    for length, status in [
        (None, 411),
        ("", 411),
        ("-1", 400),
        ("3.0", 400),
        ("٣", 400),
        ("9" * 5000, 413),
        (str(limit + 1), 413),
    ]:
        call(app, "POST", path, status, auth=auth, CONTENT_LENGTH=length, **{"wsgi.input": stream})
    stream.read.assert_not_called()


def test_body_boundaries(app):
    call(app, "POST", ROOT, 201, body=b"{}".ljust(16384))
    call(app, "POST", ROOT, 400, body=b"{}", CONTENT_LENGTH="3")
    call(app, "POST", ROOT, 415, body=b"{}", CONTENT_TYPE="text/plain")
    base, auth = workshop(app)
    call(app, "POST", base + "/picture", 415, auth=auth, body=PNG)
    _, error = call(
        app, "POST", base + "/picture", 400, auth=auth, body=b"<svg/>", CONTENT_TYPE="image/png"
    )
    assert error["error"] == "signature"
    assert app.service.pictures == {}


def test_released_card_only(app):
    base, auth = workshop(app)
    assert call(app, "GET", base + "/receipt", auth=auth)[1] == {"sender_name": None}
    call(app, "GET", base + "/cards/one", 404, auth=auth)
    for path in ["/takeback", "/grant"]:
        call(app, "POST", base + path, 409, auth=auth)
    _, result = call(app, "POST", base + "/picture", auth=auth, body=PNG, CONTENT_TYPE="image/png")
    assert result == {"asset_id": "asset"}
    assert app.service.pictures == {base.split("/")[-1]: PNG}
    assert call(app, "POST", base + "/grant", auth=auth, body=b"{}")[1] == {"granted": True}
    headers, body = call(app, "GET", base + "/cards/one", auth=auth)
    assert headers["Content-Type"] == "image/png" and body == PNG
    call(app, "GET", base + "/cards/two", 404, auth=auth)
    assert call(app, "POST", base + "/takeback", auth=auth)[1] == {"rebuilt": True}


def test_service_errors(app):
    from services.api.service import Busy, UnknownCard

    base, auth = workshop(app)
    app.service.card = Mock(side_effect=UnknownCard)
    call(app, "GET", base + "/cards/one", 404, auth=auth)
    for error, code in [(Busy, 503), (RuntimeError, 500)]:
        app.service.events = Mock(side_effect=error("private detail"))
        _, result = call(app, "GET", base + "/events", code, auth=auth)
        assert "private detail" not in str(result)


def test_third_decode_busy(app):
    from services.api import images

    base, auth = workshop(app)
    entered = Barrier(3, timeout=3)
    release = Event()
    inspect = images._inspect

    def hold(data):
        if data == PNG:
            entered.wait()
            assert release.wait(8)
        inspect(data)

    with patch.object(images, "_inspect", hold), ThreadPoolExecutor(2) as pool:
        decoding = [pool.submit(images.validate_png, PNG) for _ in range(2)]
        try:
            entered.wait()
            headers, error = call(
                app, "POST", base + "/picture", 503, auth=auth, body=b"x", CONTENT_TYPE="image/png"
            )
            assert error["error"] == "busy"
            assert int(headers["Retry-After"]) > 0
        finally:
            release.set()
        assert all(job.result() == PNG for job in decoding)


@pytest.mark.parametrize(
    "origin",
    [
        ORIGIN,
        None,
        "null",
        "https://page.invalid",
        "https://evil.page.invalid:8443",
        "https://page.invalid.evil.invalid:8443",
        "https://PAGE.INVALID:8443",
        "http://page.invalid:8443",
        ORIGIN + "/",
        ORIGIN + ".invalid",
    ],
)
@pytest.mark.parametrize("suffix", ["/grant", "/approve"])
def test_cors(app, origin, suffix):
    base = ROOT + "/" + "x" * 16
    allowed = origin == ORIGIN
    headers, _ = call(
        app,
        "OPTIONS",
        base + suffix,
        204 if allowed else 403,
        HTTP_ORIGIN=origin,
        HTTP_ACCESS_CONTROL_REQUEST_METHOD="POST",
        HTTP_ACCESS_CONTROL_REQUEST_HEADERS="authorization, content-type",
    )
    if allowed:
        assert headers["Access-Control-Allow-Origin"] == ORIGIN
        assert headers["Access-Control-Allow-Methods"] == "POST"
        assert headers["Access-Control-Allow-Headers"] == "Authorization, Content-Type"
    else:
        assert not any(k.startswith("Access-Control-") for k in headers)
    for path, code in [("/health", 200), (base + "/receipt", 401)]:
        headers, _ = call(app, "GET", path, code, HTTP_ORIGIN=origin)
        assert headers.get("Access-Control-Allow-Origin") == (ORIGIN if allowed else None)


SECOND = "https://mirror.invalid"


def test_two_page_origins(app):
    from services.api.app import ApiApp

    api = ApiApp(app.service, app.sessions, f"{ORIGIN},{SECOND}")
    grant = ROOT + "/" + "x" * 16 + "/grant"
    for origin in (ORIGIN, SECOND):
        headers, _ = call(
            api,
            "OPTIONS",
            grant,
            204,
            HTTP_ORIGIN=origin,
            HTTP_ACCESS_CONTROL_REQUEST_METHOD="POST",
        )
        assert headers["Access-Control-Allow-Origin"] == origin
        headers, _ = call(api, "GET", "/health", 200, HTTP_ORIGIN=origin)
        assert headers["Access-Control-Allow-Origin"] == origin
        assert headers["Vary"] == "Origin"
    for origin in ("https://foreign.invalid", f"{ORIGIN},{SECOND}", SECOND + "/"):
        headers, _ = call(api, "OPTIONS", grant, 403, HTTP_ORIGIN=origin)
        assert not any(k.startswith("Access-Control-") for k in headers)


@pytest.mark.parametrize(
    "page",
    [
        "",
        ",",
        f"{ORIGIN},",
        f",{ORIGIN}",
        f"{ORIGIN},{ORIGIN}",
        f"{ORIGIN}, {SECOND}",
        f"{ORIGIN},{SECOND}/",
    ],
)
def test_page_origin_list_is_exact(app, page):
    from services.api.app import ApiApp

    with pytest.raises(ValueError):
        ApiApp(app.service, app.sessions, page)


def test_preflight_contract(app):
    from services.api.routes import API_ROUTES

    components = contract()["components"]
    preflight = components["responses"]["Preflight"]
    assert "content" not in preflight
    for route in API_ROUTES:
        path = route.path.format(id="x" * 16, card="one")
        if route.need in ("owner", "owner_token"):
            call(app, "OPTIONS", path, 404, HTTP_ORIGIN=ORIGIN)
            continue
        headers, _ = call(app, "OPTIONS", path, 204, HTTP_ORIGIN=ORIGIN)
        assert preflight["headers"].keys() == headers.keys()
        dynamic = {
            "Access-Control-Allow-Origin": ORIGIN,
            "Access-Control-Allow-Methods": route.method,
        }
        for name, header in preflight["headers"].items():
            if "$ref" in header:
                header = components["headers"][header["$ref"].split("/")[-1]]
            schema = header["schema"]
            assert schema["type"] == "string"
            assert headers[name] == (dynamic[name] if name in dynamic else schema["const"])
        call(app, "OPTIONS", path, 403, HTTP_ORIGIN="https://foreign.invalid")


@pytest.mark.parametrize(
    "query",
    [
        "after=-1",
        "after=",
        "after=1.1",
        "after=x",
        "after=1&after=2",
        "wait=-2",
        "wait=nan",
        "wait=inf",
    ],
)
def test_bad_cursor_or_wait(app, query):
    base, auth = workshop(app)
    _, error = call(app, "GET", base + "/events?" + query, 400, auth=auth)
    assert error["error"] == query.split("=")[0]


@pytest.mark.parametrize("query,wait", [("", 20), ("?wait=49", 25), ("?wait=0.5", 0.5)])
def test_wait_budget(app, query, wait):
    base, auth = workshop(app)
    log = app.service.events(base.split("/")[-1])
    with patch.object(log, "stream", return_value=iter(())) as stream:
        call(app, "GET", base + "/events" + query, auth=auth)
        stream.assert_called_once_with(0, wait, clock=app.clock)


def test_event_stream_contract(app):
    base, auth = workshop(app)
    log = app.service.events(base.split("/")[-1])
    names = ["workshop.ready", "grant.loaded", "card.queued"]
    for name in names:
        log.append(name, {})
    headers, stream = call(app, "GET", base + "/events?wait=0", auth=auth)
    assert headers["Content-Type"] == "application/x-ndjson"
    lines = b"".join(stream).decode("utf-8").split("\n")
    assert lines.pop() == ""
    assert len(lines) == len(names)

    spec = contract()
    response = spec["paths"][ROOT + "/{id}/events"]["get"]["responses"]["200"]
    schema = response["content"][headers["Content-Type"]]["schema"]
    assert {"$ref": "#/components/schemas/Event"} in schema["x-item-schema"]["oneOf"]
    event = spec["components"]["schemas"]["Event"]
    assert event["additionalProperties"] is False
    for seq, line in enumerate(lines, start=1):
        record = json.loads(line)
        assert record.keys() == set(event["required"])
        assert record["name"] in event["properties"]["name"]["enum"]
        assert record["name"] == names[seq - 1]
        assert type(record["seq"]) is int and record["seq"] == seq
        assert datetime.fromisoformat(record["time"]).tzinfo == UTC
        assert isinstance(record["data"], dict)


def test_stream_and_resume(app):
    base, auth = workshop(app)
    other, _ = workshop(app)
    app.service.events(other.split("/")[-1]).append("card.queued", {})
    log = app.service.events(base.split("/")[-1])
    log.append("workshop.ready", {})
    headers, stream = call(app, "GET", base + "/events?wait=3", auth=auth)
    assert headers["Content-Type"] == "application/x-ndjson"
    first = next(stream)
    assert first.endswith(b"\n") and json.loads(first)["name"] == "workshop.ready"
    with ThreadPoolExecutor(1) as pool:
        result = pool.submit(next, stream)
        log.append("grant.loaded", {})
        second = json.loads(result.result(timeout=1))
        assert (second["seq"], second["name"]) == (2, "grant.loaded")
    stream.close()
    log.append("card.made", {})
    _, resumed = call(app, "GET", base + "/events?after=2&wait=0", auth=auth)
    assert [json.loads(line)["seq"] for line in resumed] == [3]


def test_serve(app):
    with patch("services.api.app.make_server") as factory:
        app.serve("localhost", 0)
    host, port, target, server, handler = factory.call_args.args
    assert (host, port, target) == ("localhost", 0, app)
    assert issubclass(server, ThreadingMixIn) and server.daemon_threads
    handler.log_message(None, "quiet")
    factory.return_value.__enter__.return_value.serve_forever.assert_called_once()


def test_early_http_errors_are_private():
    from services.api.app import _QuietHandler

    handler = _QuietHandler.__new__(_QuietHandler)
    handler.requestline = "bad"
    handler.request_version = "HTTP/0.9"
    handler.command = None
    handler.wfile = BytesIO()
    handler.send_error(400, "bad request")
    raw = handler.wfile.getvalue()
    assert b"Cache-Control: private, no-store\r\n" in raw
    assert b"X-Content-Type-Options: nosniff\r\n" in raw
    assert b"Content-Type: application/json\r\n" in raw
    assert set(json.loads(raw.split(b"\r\n\r\n")[1])) == {"error", "fix"}


def test_total_body_deadline(app):
    now = 0

    class SlowBody(BytesIO):
        def read1(self, size):
            nonlocal now
            now += 11
            return self.read(1)

    stream = SlowBody(b"{}")
    connection = Mock()
    connection.gettimeout.return_value = 30
    with patch("services.api.app.time") as timer:
        timer.monotonic.side_effect = lambda: now
        _, error = call(
            app,
            "POST",
            ROOT,
            400,
            CONTENT_LENGTH="2",
            **{"wsgi.input": stream, "api.connection": connection},
        )
    assert error["error"] == "body"
    assert [c.args[0] for c in connection.settimeout.call_args_list] == [20, 9, 30]
    assert not app.service.senders


def test_read_partial_body(app):
    stream = Mock(spec=["read"])
    stream.read.side_effect = [b"{", b"}"]
    call(app, "POST", ROOT, 201, CONTENT_LENGTH="2", **{"wsgi.input": stream})
    assert [c.args[0] for c in stream.read.call_args_list] == [2, 1]


def test_request_thread_cap():
    from services.api.app import _QuietHandler, _ThreadedServer

    address = ("127.0.0.1", 0)
    with (
        _ThreadedServer(address, _QuietHandler, bind_and_activate=False) as server,
        patch.object(ThreadingMixIn, "process_request") as start,
        patch.object(ThreadingMixIn, "process_request_thread") as worker,
    ):
        for _ in range(64):
            server.process_request(Mock(), address)
        assert start.call_count == 64
        request = Mock()
        server.process_request(request, address)
        assert start.call_count == 64
        request.recv.assert_not_called()
        request.makefile.assert_not_called()
        request.close.assert_called_once()
        headers, body = request.sendall.call_args.args[0].split(b"\r\n\r\n")
        assert b"503 Service Unavailable" in headers
        assert b"Retry-After: " in headers
        assert b"Content-Type: application/json" in headers
        assert set(json.loads(body)) == {"error", "fix"}
        server.process_request_thread(Mock(), address)
        worker.assert_called_once()
        server.process_request(Mock(), address)
        assert start.call_count == 65


def test_create_bucket(app):
    from services.api.app import ApiApp

    now = 0.0
    api = ApiApp(app.service, app.sessions, ORIGIN, clock=lambda: now)
    with ThreadPoolExecutor(10) as pool:
        list(pool.map(lambda i: call(api, "POST", ROOT, 201, REMOTE_ADDR=str(i)), range(10)))
    headers, error = call(api, "POST", ROOT, 503, REMOTE_ADDR="new")
    assert error["error"] == "busy"
    assert headers["Retry-After"] == "2"
    assert len(app.service.senders) == 10
    now = 1.99
    call(api, "POST", ROOT, 503)
    now = 2.0
    call(api, "POST", ROOT, 201)
    call(api, "POST", ROOT, 503)
    now = 120.0
    for _ in range(10):
        call(api, "POST", ROOT, 201)
    call(api, "POST", ROOT, 503)
    call(api, "GET", "/health")


def test_service_at_capacity(app):
    from services.api.service import Busy

    app.service.create = Mock(side_effect=Busy)
    headers, error = call(app, "POST", ROOT, 503)
    assert error["error"] == "busy"
    assert int(headers["Retry-After"]) > 0


def test_sender_raw_limit(app):
    name = " " * 79 + "x"
    base, auth = workshop(app, sender_name=name)
    assert call(app, "GET", base + "/receipt", auth=auth)[1]["sender_name"] == name
    body = json.dumps({"sender_name": name + " "}).encode()
    assert call(app, "POST", ROOT, 400, body=body)[1]["error"] == "sender_name"
    assert len(app.service.senders) == 1


@pytest.mark.parametrize("bad", ["..", "%2e%2e", "x" * 16 + "\0", "a%2Fb", "a/b", "x" * 65])
def test_bad_path_before_auth(app, bad):
    with patch.object(app.sessions, "check", wraps=app.sessions.check) as check:
        call(app, "GET", f"{ROOT}/{bad}/receipt", 404)
        call(app, "GET", f"{ROOT}/{'x' * 16}/cards/{bad}", 404)
        check.assert_not_called()


def test_path_bounds(app):
    call(app, "GET", f"{ROOT}/{'x' * 15}/receipt", 404)
    for size in (16, 64):
        path = f"{ROOT}/{'aZ_-' * (size // 4)}/cards/"
        call(app, "GET", path + "0", 401)
        call(app, "GET", path + "aZ_-" * 16, 401)
        call(app, "GET", path, 404)


def test_preflight_max_age(app):
    headers, _ = call(app, "OPTIONS", ROOT, 204, HTTP_ORIGIN=ORIGIN)
    assert headers["Access-Control-Max-Age"] == "600"


def test_bearer_challenge(app):
    base, _ = workshop(app)
    _, other = workshop(app)
    path = base + "/receipt"
    assert call(app, "GET", path, 401)[0]["WWW-Authenticate"] == "Bearer"
    assert "WWW-Authenticate" not in call(app, "GET", path, 403, auth=other)[0]


def send_large_picture(app, client):
    base, auth = workshop(app)
    headers = {"Authorization": auth, "Content-Type": "image/png"}
    try:
        client.request("POST", base + "/picture", bytes(3 * 1024 * 1024), headers)
        with client.getresponse() as response:
            assert response.status == 413
            assert response.getheader("Content-Type") == "application/json"
            error = json.loads(response.read())
            assert set(error) == {"error", "fix"}
            assert error["error"] == "Content-Length"
    finally:
        client.close()


def test_large_picture_socket_pair(app):
    from services.api.app import _QuietHandler, _ThreadedServer

    address = ("127.0.0.1", 0)
    with _ThreadedServer(address, _QuietHandler, bind_and_activate=False) as server:
        server.server_name, server.server_port = address
        server.setup_environ()
        server.set_app(app)
        client = HTTPConnection(*address)
        client.sock, peer = socket.socketpair()
        client.sock.settimeout(5)
        server.process_request(peer, address)
        send_large_picture(app, client)


@pytest.mark.live
def test_large_picture_loopback(app):
    started = Queue()

    def capture(*args):
        server = make_server(*args)
        started.put(server)
        return server

    with patch("services.api.app.make_server", capture), ThreadPoolExecutor(1) as pool:
        worker = pool.submit(app.serve, "127.0.0.1", 0)
        server = started.get(timeout=5)
        try:
            send_large_picture(app, HTTPConnection(*server.server_address, timeout=5))
        finally:
            server.shutdown()
            worker.result(timeout=5)


def test_approve(app):
    base, auth = workshop(app)
    path = base + "/approve"
    app.service.approve = Mock(return_value={"approved": True})
    for value in [None, 12345678, "x" * 7, "a" * 65, "abcdefgh\n", "abc/defg"]:
        call(app, "POST", path, 400, auth=auth, body=json.dumps({"request": value}).encode())
    for invalid in [b"", b"{}", b'{"request":"abcd1234","extra":0}']:
        call(app, "POST", path, 400, auth=auth, body=invalid)
    app.service.approve.assert_not_called()
    for value in ["aA0-_abc", "x" * 64]:
        body = json.dumps({"request": value}).encode()
        headers, data = call(app, "POST", path, auth=auth, body=body, HTTP_ORIGIN=ORIGIN)
        assert headers["Access-Control-Allow-Origin"] == ORIGIN
        assert data == {"approved": True}
        app.service.approve.assert_called_with(base.split("/")[-1], value)

    from services.api.service import UnknownRequest, WrongState

    app.service.approve.side_effect = UnknownRequest
    assert call(app, "POST", path, 404, auth=auth, body=body)[1]["error"] == "request"
    app.service.approve.side_effect = WrongState
    call(app, "POST", path, 409, auth=auth, body=body)
