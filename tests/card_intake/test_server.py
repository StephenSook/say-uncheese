"""Test intake directly and use a threaded WSGI server for HTTP framing."""

import hmac
import json
import socket
import time
import warnings
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from hashlib import sha256
from http.client import HTTPResponse
from io import BytesIO
from pathlib import Path
from socketserver import ThreadingMixIn
from stat import S_IMODE
from threading import Barrier, Event, Thread
from unittest.mock import Mock, patch
from wsgiref.simple_server import make_server

import pytest
from PIL import Image

from services.card_intake import server
from services.card_intake.server import IntakeApp
from services.renderer_py.render import approved_recipe, manifest, render

SANDBOX = "abcdef012345"
JOB = "job-123"
PATH = f"/intake/{JOB}"
HELPER = "Desk_2-a"
PICTURE = "/p/Blue_sky-1.png"


def request(app, method, path, status, body=b"", **headers):
    headers.setdefault("HTTP_X_SANDBOX_ID", SANDBOX)
    env = {
        "REQUEST_METHOD": method,
        "PATH_INFO": path,
        "wsgi.input": BytesIO(body),
        **{key: value for key, value in headers.items() if value is not None},
    }
    response = []

    def start_response(line, fields):
        response.append((int(line.split()[0]), dict(fields)))

    data = b"".join(app(env, start_response))
    [(code, fields)] = response
    assert code == status
    assert fields["Cache-Control"] == "no-store"
    assert int(fields["Content-Length"]) == len(data)
    if data:
        assert fields["Content-Type"] == "application/json"
        return json.loads(data)


@pytest.mark.parametrize("picture", [PICTURE, None])
def test_plan(tmp_path, picture):
    app = IntakeApp(tmp_path)
    app.register(JOB, HELPER, picture, ["globe-v1"], sandbox_id=SANDBOX)
    assert request(app, "GET", PATH + "/plan", 200) == {
        "job_id": JOB,
        "helper_id": HELPER,
        "picture_path": picture,
    }


@pytest.mark.parametrize(
    ("job", "helper", "picture", "recipes"),
    [
        ("ab", HELPER, None, ["foil-v1"]),
        ("-ab", HELPER, None, ["foil-v1"]),
        ("ABC", HELPER, None, ["foil-v1"]),
        ("a" * 64, HELPER, None, ["foil-v1"]),
        (JOB, "", None, ["foil-v1"]),
        (JOB, "a" * 65, None, ["foil-v1"]),
        (JOB, "a/b", None, ["foil-v1"]),
        (JOB, HELPER, "/p/../file", ["foil-v1"]),
        (JOB, HELPER, "/p/.file", ["foil-v1"]),
        (JOB, HELPER, "/p/" + "a" * 101, ["foil-v1"]),
        (JOB, HELPER, "/b/file", ["foil-v1"]),
        (JOB, HELPER, PICTURE, ["foil-v1", "other"]),
    ],
)
def test_invalid_registration(tmp_path, job, helper, picture, recipes):
    with pytest.raises(ValueError):
        IntakeApp(tmp_path).register(job, helper, picture, recipes, sandbox_id=SANDBOX)


def test_duplicate_job_cannot_replace_plan(tmp_path):
    app = IntakeApp(tmp_path)
    app.register(JOB, HELPER, PICTURE, ["post-v1"], sandbox_id=SANDBOX)
    with pytest.raises(ValueError):
        app.register(JOB, "other", None, ["foil-v1"], sandbox_id=SANDBOX)
    assert request(app, "GET", PATH + "/plan", 200)["helper_id"] == HELPER


def test_request_log(app):
    start = time.monotonic()
    request(app, "GET", PATH + "/plan", 200)
    request(app, "POST", PATH, 404, b"private", HTTP_X_SANDBOX_ID="wrong")
    request(app, "GET", "/intake/unknown/plan", 404)
    request(app, "GET", "/other", 404)
    rows = app.requests(JOB)
    assert [(r["method"], r["kind"], r["sandbox_match"], r["status"]) for r in rows] == [
        ("GET", "plan", True, 200),
        ("POST", "card", False, 404),
    ]
    for row in rows:
        assert set(row) == {
            "method",
            "kind",
            "job_id",
            "sandbox_match",
            "status",
            "start_monotonic",
            "time",
            "duration_ms",
        }
        assert row["job_id"] == JOB
        assert start <= row["start_monotonic"] <= time.monotonic()
        assert datetime.fromisoformat(row["time"]).tzinfo == UTC
        assert row["duration_ms"] >= 0
    assert app.requests("unknown")[0]["sandbox_match"] is None
    assert app.requests(None)[0]["kind"] == "other"
    rows[0]["status"] = 0
    assert app.requests(JOB)[0]["status"] == 200


def test_request_log_keeps_latest_across_jobs(app):
    request(app, "GET", PATH, 405)
    for _ in range(499):
        request(app, "GET", PATH + "/plan", 200)
    request(app, "GET", "/intake/unknown/plan", 404)
    assert [row["status"] for row in app.requests(JOB)] == [200] * 499
    assert len(app.requests("unknown")) == 1


def test_request_log_on_response_exception(app):
    env = {"PATH_INFO": PATH + "/plan", "REQUEST_METHOD": "GET", "HTTP_X_SANDBOX_ID": SANDBOX}
    with pytest.raises(OSError):
        app(env, Mock(side_effect=OSError))
    assert [row["status"] for row in app.requests(JOB)] == [500]


def test_routes(tmp_path):
    app = IntakeApp(tmp_path)
    app.register(JOB, HELPER, None, ["foil-v1"], sandbox_id=SANDBOX)
    request(app, "POST", PATH + "/plan", 405)
    request(app, "GET", PATH, 405)
    request(app, "GET", "/intake/unknown/plan", 404)
    request(app, "POST", "/intake/unknown", 404)
    request(app, "POST", PATH + "/register", 404)
    request(app, "GET", "/intake/Bad/plan", 404)


@pytest.mark.parametrize("method", ["HEAD", "PUT"])
@pytest.mark.parametrize("path", [PATH, PATH + "/plan"])
def test_unsupported_method(app, method, path):
    request(app, method, path, 405)


def test_serve_uses_threads(tmp_path):
    app = IntakeApp(tmp_path)
    with patch("services.card_intake.server.make_server") as factory:
        app.serve("localhost", 0)
    host, port, target, server_class, handler = factory.call_args.args
    assert (host, port, target) == ("localhost", 0, app)
    assert issubclass(server_class, ThreadingMixIn)
    assert server_class.daemon_threads
    assert handler is server._QuietHandler
    factory.return_value.__enter__.return_value.serve_forever.assert_called_once()


def test_default_timeouts(tmp_path):
    assert server._QuietHandler.timeout == 30
    assert IntakeApp(tmp_path).acquire_timeout == 30
    assert IntakeApp(tmp_path).request_wait == 120


def picture(fmt="PNG"):
    buf = BytesIO()
    Image.new("RGB", (12, 8), (40, 80, 120)).save(buf, format=fmt)
    return buf.getvalue()


@pytest.fixture
def app(tmp_path):
    app = IntakeApp(tmp_path)
    app.register(
        JOB, HELPER, PICTURE, iter(["globe-v1", "envelope-v1", "tag-v1"]), sandbox_id=SANDBOX
    )
    return app


@pytest.fixture(scope="module")
def connect(tmp_path_factory):
    app = IntakeApp(tmp_path_factory.mktemp("intake"), socket_timeout=1)
    app.register(JOB, HELPER, PICTURE, ["globe-v1"], sandbox_id=SANDBOX)
    address = ("127.0.0.1", 0)
    try:
        httpd = make_server(*address, app, server._ThreadedServer, server._QuietHandler)
    except PermissionError:
        # A sandbox may deny bind. Give the same server connected sockets directly.
        warnings.warn("Loopback bind denied. Testing WSGI over socket pairs.", stacklevel=2)
        with server._ThreadedServer(
            address, server._QuietHandler, bind_and_activate=False
        ) as httpd:
            httpd.server_name, httpd.server_port = address
            httpd.setup_environ()
            httpd.set_app(app)

            def pair():
                client, peer = socket.socketpair()
                httpd.process_request(peer, address)
                return client

            yield pair
        return
    with httpd:
        thread = Thread(target=httpd.serve_forever)
        thread.start()
        try:
            yield lambda: socket.create_connection(httpd.server_address, timeout=4)
        finally:
            httpd.shutdown()
            thread.join()


@pytest.fixture
def patient(tmp_path):
    """A server that waits 3 seconds for a request, then 1 second for each part of it."""
    app = IntakeApp(tmp_path, socket_timeout=1, request_wait=3)
    app.register(JOB, HELPER, PICTURE, ["globe-v1"], sandbox_id=SANDBOX)
    with server._ThreadedServer(
        ("127.0.0.1", 0), server._QuietHandler, bind_and_activate=False
    ) as httpd:
        httpd.server_name, httpd.server_port = "127.0.0.1", 0
        httpd.setup_environ()
        httpd.set_app(app)
        httpd.handle_error = lambda *_: None
        peers = []

        def connect():
            client, peer = socket.socketpair()
            peers.append(client)
            httpd.process_request(peer, ("127.0.0.1", 0))
            client.settimeout(8)
            return client

        yield connect
        for client in peers:
            client.close()


def test_a_connection_may_wait_for_the_picture_before_it_speaks(patient):
    """The card worker opens the hand-in connection first, downloads, and then sends.

    In the control run of 2026-12-20 13:30Z the download took 35 seconds. The server had hung
    up after 30, so a whole picture ended in INTAKE_FAILED.
    """
    client = patient()
    time.sleep(1.6)  # Longer than the limit for each part, shorter than the wait.
    client.sendall(f"GET {PATH}/plan HTTP/1.0\r\nX-Sandbox-Id: {SANDBOX}\r\n\r\n".encode())
    with HTTPResponse(client) as response:
        response.begin()
        assert response.status == 200


@pytest.mark.parametrize(
    ("sent", "least", "most"),
    [(b"", 2.5, 5), (b"GET / HTTP/1.0\r\n", 0.5, 2.5)],
    ids=["silent", "began"],
)
def test_a_connection_that_never_finishes_is_closed(patient, sent, least, most):
    client = patient()
    start = time.monotonic()
    client.sendall(sent)
    while client.recv(4096):
        pass
    assert least <= time.monotonic() - start <= most


def raw_request(connect, data, status, *, eof=False):
    with connect() as client:
        client.settimeout(4)
        client.sendall(data)
        if eof:
            client.shutdown(socket.SHUT_WR)
        with HTTPResponse(client) as response:
            response.begin()
            assert response.status == status
            assert response.getheader("Cache-Control") == "no-store"
            return response.read()


@pytest.mark.parametrize(
    ("length", "eof", "field"),
    [(1, False, "body"), (999, True, "Content-Length"), (999, False, "Content-Length")],
    ids=["short-declaration", "early-eof", "read-timeout"],
)
def test_socket_length(connect, length, eof, field):
    headers = (
        f"POST {PATH} HTTP/1.0\r\n"
        f"X-Sandbox-Id: {SANDBOX}\r\n"
        f"X-Helper-Id: {HELPER}\r\n"
        "X-Recipe-Id: globe-v1\r\n"
        "X-Photo: present\r\n"
        "Content-Type: application/octet-stream\r\n"
        f"Content-Length: {length}\r\n\r\n"
    )
    body = raw_request(connect, headers.encode() + picture(), 400, eof=eof)
    check_error(json.loads(body), field)


@pytest.mark.parametrize("status", [400, 414])
def test_http_error_no_store(connect, status):
    line = b"bad request" if status == 400 else b"GET /" + b"x" * 65530
    raw_request(connect, line + b"\r\n", status)


def post(app, body=b"", status=201, path=PATH, **changes):
    headers = {
        "HTTP_X_RECIPE_ID": "globe-v1",
        "HTTP_X_HELPER_ID": HELPER,
        "HTTP_X_PHOTO": "present" if body else "none",
        "CONTENT_TYPE": "application/octet-stream",
        "CONTENT_LENGTH": str(len(body)),
    }
    return request(app, "POST", path, status, body, **(headers | changes))


def check_error(data, field):
    assert set(data) == {"error", "field", "fix"}
    assert data["field"] == field
    assert data["error"].strip()
    assert data["fix"].strip()


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"path": "/intake/Bad"}, "job_id"),
        ({"path": "/intake/ab"}, "job_id"),
        ({"HTTP_X_HELPER_ID": None}, "X-Helper-Id"),
        ({"HTTP_X_HELPER_ID": "a b"}, "X-Helper-Id"),
        ({"HTTP_X_RECIPE_ID": None}, "X-Recipe-Id"),
        ({"HTTP_X_RECIPE_ID": "../file"}, "X-Recipe-Id"),
        ({"HTTP_X_RECIPE_ID": "post-v1"}, "X-Recipe-Id"),
        ({"HTTP_X_RECIPE_ID": "envelope-v1"}, "X-Photo"),
        ({"HTTP_X_RECIPE_ID": "tag-v1"}, "X-Photo"),
        ({"HTTP_X_PHOTO": None}, "X-Photo"),
        ({"HTTP_X_PHOTO": "yes"}, "X-Photo"),
        ({"HTTP_X_PHOTO": "none"}, "Content-Length"),
        ({"CONTENT_TYPE": None}, "Content-Type"),
        ({"CONTENT_TYPE": "image/png"}, "Content-Type"),
        ({"CONTENT_LENGTH": None}, "Content-Length"),
        ({"CONTENT_LENGTH": ""}, "Content-Length"),
        ({"CONTENT_LENGTH": "-1"}, "Content-Length"),
        ({"CONTENT_LENGTH": "1.5"}, "Content-Length"),
        ({"CONTENT_LENGTH": "0"}, "Content-Length"),
        ({"CONTENT_LENGTH": "1"}, "body"),
        ({"CONTENT_LENGTH": "999"}, "Content-Length"),
    ],
)
def test_invalid_post(app, changes, field):
    check_error(post(app, picture(), 400, **changes), field)


def test_bad_body(app, tmp_path):
    check_error(post(app, b"not a picture", 400), "body")
    check_error(post(app, picture("GIF"), 400), "body")
    check_error(post(app, status=400, HTTP_X_PHOTO="present"), "Content-Length")
    assert not list(tmp_path.rglob("*"))


def test_no_planned_picture(tmp_path):
    app = IntakeApp(tmp_path)
    app.register(JOB, HELPER, None, ["globe-v1"], sandbox_id=SANDBOX)
    check_error(post(app, picture(), 400), "X-Photo")


def test_other_helper(app):
    with patch.object(hmac, "compare_digest", wraps=hmac.compare_digest) as compare:
        check_error(post(app, status=403, HTTP_X_HELPER_ID="other"), "X-Helper-Id")
    compare.assert_any_call(SANDBOX, SANDBOX)
    compare.assert_called_with("other", HELPER)


@pytest.mark.parametrize("size", [5, 10 * 1024 * 1024])
def test_accepted_length(app, size):
    body = bytes(size)
    with (
        patch.object(server, "decode_photo") as decode,
        patch.object(server, "render", return_value=b"png"),
    ):
        result = post(app, body, CONTENT_LENGTH=f"{size:04d}")
    decode.assert_called_once_with(body)
    assert result["photo_sha256"] == sha256(body).hexdigest()


def test_over_default_limit(app):
    post(app, bytes(10 * 1024 * 1024 + 1), 413)


def test_body_limit(tmp_path):
    photo = picture()
    app = IntakeApp(tmp_path, max_bytes=len(photo) - 1)
    app.register(JOB, HELPER, PICTURE, ["globe-v1"], sandbox_id=SANDBOX)
    post(app, photo, 413)


@pytest.mark.parametrize("fmt", ["PNG", "JPEG"])
def test_photo_card(app, tmp_path, fmt):
    photo = picture(fmt)
    result = post(app, photo)
    folder = tmp_path / "jobs" / JOB / "1"
    card = folder / "card.png"
    digest = sha256(photo).hexdigest()
    assert result == {
        "job_id": JOB,
        "recipe_id": "globe-v1",
        "version": 1,
        "card_sha256": sha256(card.read_bytes()).hexdigest(),
        "photo_sha256": digest,
    }
    manifest = json.loads((folder / "manifest.json").read_bytes())
    assert manifest["recipe"]["assets"] == {"photo": digest}
    assert manifest["png_sha256"] == result["card_sha256"]
    [record] = app.cards(JOB)
    assert Path(record["path"]) == card
    assert {"job_id": JOB, **{k: v for k, v in record.items() if k != "path"}} == result
    files = set()
    for entry in tmp_path.rglob("*"):
        if entry.is_dir():
            assert S_IMODE(entry.stat().st_mode) == 0o700
        else:
            files.add(entry)
            assert S_IMODE(entry.stat().st_mode) == 0o600
            assert photo not in entry.read_bytes()
    assert files == {card, folder / "manifest.json"}


def test_only_the_host_can_set_the_greeting(tmp_path):
    app = IntakeApp(tmp_path)
    line = "Welcome to your new home!"
    app.register(JOB, HELPER, PICTURE, ["globe-v1"], SANDBOX, greeting=line)
    check_error(post(app, b'{"greeting":"Other words"}', 400), "body")
    body = picture() + b"greeting=Other words"
    post(app, body, QUERY_STRING="greeting=Other+words", HTTP_X_GREETING="Other words")
    [record] = app.cards(JOB)
    path = Path(record["path"])
    recipe = json.loads(path.with_name("manifest.json").read_bytes())["recipe"]
    digest = sha256(body).hexdigest()
    assert recipe["greeting"] == line
    assert recipe["assets"] == {"photo": digest}
    assert path.read_bytes() == render(recipe, {digest: body})


@pytest.mark.parametrize(
    ("design", "line"), [("tag-v1", "Welcome home"), ("post-v1", "See my photo")]
)
def test_invalid_greeting_registration(tmp_path, design, line):
    app = IntakeApp(tmp_path)
    with pytest.raises(ValueError):
        app.register(JOB, HELPER, None, [design], SANDBOX, greeting=line)
    assert not app.jobs


def test_clean_card(tmp_path):
    app = IntakeApp(tmp_path)
    app.register(JOB, HELPER, None, ["globe-v1"], sandbox_id=SANDBOX)
    result = post(app)
    expected = render(approved_recipe("globe-v1"))
    assert result["photo_sha256"] is None
    assert result["card_sha256"] == sha256(expected).hexdigest()
    [record] = app.cards(JOB)
    assert Path(record["path"]).read_bytes() == expected
    assert record["photo_sha256"] is None


def test_concurrent_versions(app, monkeypatch):
    ready = Barrier(8)
    versions = server._versions
    recipe = approved_recipe("globe-v1")

    def slow_versions(folder):
        snapshot = versions(folder)
        time.sleep(0.02)
        return snapshot

    def submit(index):
        png = bytes([index])
        ready.wait(timeout=5)
        return app._store(JOB, png, manifest(recipe, png))

    monkeypatch.setattr(server, "_versions", slow_versions)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(submit, range(8)))
    cards = app.cards(JOB)
    assert [card["version"] for card in cards] == sorted(results) == list(range(1, 9))
    for index, version in enumerate(results):
        card = cards[version - 1]
        assert Path(card["path"]).read_bytes() == bytes([index])
        assert card["card_sha256"] == sha256(bytes([index])).hexdigest()


def test_busy_before_body_read(tmp_path, monkeypatch):
    app = IntakeApp(tmp_path, acquire_timeout=0.05)
    app.register(JOB, HELPER, PICTURE, ["globe-v1"], sandbox_id=SANDBOX)
    ready = Barrier(2)
    writing = Event()
    release = Event()
    write = server._write

    def render_both(*args):
        ready.wait(timeout=5)
        return b"png"

    def wait_in_store(path, data):
        assert app.lock.locked()
        writing.set()
        assert release.wait(timeout=5)
        write(path, data)

    monkeypatch.setattr(server, "_write", wait_in_store)
    monkeypatch.setattr(server, "render", render_both)
    with ThreadPoolExecutor(max_workers=3) as pool:
        pending = [pool.submit(post, app, picture()) for _ in range(2)]
        try:
            assert writing.wait(timeout=5)
            plan = pool.submit(request, app, "GET", PATH + "/plan", 200)
            assert plan.result(timeout=2)["job_id"] == JOB
            assert pool.submit(app.requests, JOB).result(timeout=2)[0]["kind"] == "plan"
            stream = Mock(spec=["read"])
            stream.read.return_value = b""
            result = post(app, picture(), 503, **{"wsgi.input": stream})
            stream.read.assert_not_called()
            check_error(result, None)
            assert result["fix"] == "Retry in a few seconds."
            assert app.lock.locked()
        finally:
            release.set()
        assert sorted(task.result()["version"] for task in pending) == [1, 2]


def test_internal_error(app, capsys):
    with patch.object(server, "render", side_effect=RuntimeError("private detail")):
        assert post(app, status=500) == {"error": "internal error"}
    assert capsys.readouterr().err.strip() == "RuntimeError"
    assert [row["status"] for row in app.requests(JOB)] == [500]


def test_interrupted_upload(app):
    class Interrupted:
        def read(self, size):
            raise ConnectionResetError

    result = post(app, picture(), 400, **{"wsgi.input": Interrupted()})
    check_error(result, "Content-Length")
    assert app.cards(JOB) == []


def test_failed_publish_leaves_no_version(app, tmp_path):
    with patch.object(Path, "rename", side_effect=OSError("write failed")):
        assert post(app, picture(), 500) == {"error": "internal error"}
    assert not list((tmp_path / "jobs" / JOB).iterdir())
    assert app.cards(JOB) == []
    assert post(app)["version"] == 1


@pytest.mark.parametrize("sandbox", [None, "abcdef012346", "é"])
@pytest.mark.parametrize("method", ["GET", "POST"])
def test_other_sandbox_is_unknown(app, method, sandbox):
    suffix = "/plan" if method == "GET" else ""
    stream = Mock(spec=["read"])
    for path in ["/intake/unknown", PATH]:
        assert (
            request(
                app, method, path + suffix, 404, HTTP_X_SANDBOX_ID=sandbox, **{"wsgi.input": stream}
            )
            is None
        )
    stream.read.assert_not_called()


@pytest.mark.parametrize("sandbox", ["", "not-hex", "a" * 13, None])
def test_invalid_sandbox(tmp_path, sandbox):
    with pytest.raises(ValueError, match="sandbox_id"):
        IntakeApp(tmp_path).register(JOB, HELPER, None, ["globe-v1"], sandbox_id=sandbox)
