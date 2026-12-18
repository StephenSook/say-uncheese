"""Call the model proxy with in-memory requests and responses."""

import json
import secrets
import stat
import time
from hashlib import sha256
from io import BytesIO
from socketserver import ThreadingMixIn
from unittest.mock import MagicMock, Mock

import pytest


@pytest.fixture
def upstream():
    factory = Mock()
    response = factory.return_value.getresponse.return_value
    response.status = 200
    response.reason = "OK"
    response.getheaders.return_value = [
        ("Content-Type", "text/event-stream"),
        ("Transfer-Encoding", "chunked"),
        ("Connection", "keep-alive, X-Local"),
        ("X-Local", "omit"),
    ]
    response.read1.side_effect = [b"data: hello\n\n", b"data: done\n\n", b""]
    return factory


@pytest.fixture
def app(tmp_path, upstream):
    from services.model_proxy import ModelProxy

    return ModelProxy(
        "https://model.invalid:8443/v1/",
        record=tmp_path / "requests.jsonl",
        build_id="current",
        connection_factory=upstream,
    )


def request(app, body=b"", **extra):
    environ = {
        "REQUEST_METHOD": "POST",
        "PATH_INFO": "/chat",
        "CONTENT_TYPE": "application/json",
        "CONTENT_LENGTH": str(len(body)),
        "wsgi.input": BytesIO(body),
        **extra,
    }
    start = Mock()
    data = b"".join(app(environ, start))
    status, headers = start.call_args.args
    return int(status[:3]), dict(headers), data


def test_chat_preserves_bytes_and_headers(app, upstream):
    body = b'{ "messages": [{"role":"user","content":"hi","images":[]}]}\n'
    status, headers, _ = request(
        app,
        body,
        QUERY_STRING="stream=true",
        HTTP_HOST="local.invalid",
        HTTP_ACCEPT="text/event-stream",
        HTTP_CONNECTION="X-Local",
        HTTP_X_LOCAL="omit",
    )
    assert status == 200
    assert headers == {"Content-Type": "text/event-stream"}
    upstream.assert_called_once_with("model.invalid", 8443, timeout=30)
    upstream.return_value.request.assert_called_once_with(
        "POST",
        "/v1/chat?stream=true",
        body=body,
        headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
    )


def test_empty_request_and_escaped_path(app, upstream):
    status, _, _ = request(app, REQUEST_METHOD="DELETE", PATH_INFO="/models/a b", CONTENT_LENGTH="")
    assert status == 200
    sent = upstream.return_value.request.call_args
    assert sent.args == ("DELETE", "/v1/models/a%20b")
    assert sent.kwargs["body"] == b""


@pytest.mark.parametrize("disconnect", [False, True])
def test_stream_reads_on_demand_and_closes(app, upstream, disconnect):
    conn = upstream.return_value
    response = conn.getresponse.return_value
    stream = iter(app({"REQUEST_METHOD": "GET", "PATH_INFO": "/events"}, Mock()))
    assert next(stream) == b"data: hello\n\n"
    assert response.read1.call_count == 1
    conn.close.assert_not_called()
    if disconnect:
        stream.close()
        assert response.read1.call_count == 1
    else:
        assert next(stream) == b"data: done\n\n"
        assert response.read1.call_count == 2
        assert list(stream) == []
    response.close.assert_called_once()
    conn.close.assert_called_once()


def test_serve_uses_threaded_server_with_timeout(app, monkeypatch):
    make = MagicMock()
    monkeypatch.setattr("services.model_proxy.proxy.make_server", make)
    app.serve("localhost", 0)
    host, port, target, server, handler = make.call_args.args
    assert (host, port, target) == ("localhost", 0, app)
    assert issubclass(server, ThreadingMixIn)
    assert server.daemon_threads is True
    assert handler.timeout == 30
    make.return_value.__enter__.return_value.serve_forever.assert_called_once()


def assert_refused(app, upstream, body, rule, expected=400, **extra):
    status, headers, data = request(app, body, **extra)
    assert status == expected
    assert headers["Content-Type"] == "application/json"
    assert headers["Cache-Control"] == "no-store"
    error = json.loads(data)
    assert set(error) == {"error", "rule", "fix"}
    assert error["rule"] == rule
    assert error["error"] and error["fix"]
    upstream.assert_not_called()


@pytest.mark.parametrize("kind", ["image", "image_url", "input_image", "image_file"])
def test_image_part(app, upstream, kind):
    body = json.dumps({"messages": [{"content": [{"type": kind}]}]}).encode()
    assert_refused(app, upstream, body, "image_part")


@pytest.mark.parametrize(
    ("body", "rule"),
    [
        (b'{"messages":[{"other":{"images":["x"]}}]}', "images"),
        (b'{"images":["x"],"images":[]}', "images"),
        (b'{"text":"prefix: ' + b"Z+/=_-ab" * 32 + b'!"}', "base64"),
        (b'"' + b"aB05" * 64 + b'"', "hex"),
        (b'{"' + b"Z" * 256 + b'":true}', "base64"),
        (b'"' + b"Z" * 255 + b'\\u005a"', "base64"),
        (b"plain text", "not_json"),
        (b"NaN", "not_json"),
        (b"\xff", "not_json"),
    ],
    ids=["nested", "duplicate", "base64", "hex", "key", "escape", "text", "nan", "bytes"],
)
def test_body_rules(app, upstream, body, rule):
    assert_refused(app, upstream, body, rule)


def test_registered_picture_digest(app, upstream):
    digest = sha256(b"picture").hexdigest()
    app.picture_digests = lambda: {digest}
    assert_refused(app, upstream, f'"before{digest}after"'.encode(), "picture_digest")


def test_run_boundary_at_body_limit(app, upstream):
    body = b'"' + b"Z" * 255 + b'"'
    assert_refused(app, upstream, b'"Z' + body[1:], "base64")
    app.max_body = len(body)
    assert request(app, body)[0] == 200
    assert upstream.return_value.request.call_args.kwargs["body"] == body


def test_oversize_never_reads_body(app, upstream):
    stream = BytesIO(b'"large"')
    app.max_body = 4
    assert_refused(app, upstream, stream.getvalue(), "too_large", 413, **{"wsgi.input": stream})
    assert stream.tell() == 0


@pytest.mark.parametrize(
    "extra",
    [
        {"CONTENT_LENGTH": "-1"},
        {"CONTENT_LENGTH": "bad"},
        {"CONTENT_LENGTH": "8"},
        {"HTTP_TRANSFER_ENCODING": "chunked"},
    ],
)
def test_invalid_or_incomplete_body_length(app, upstream, extra):
    assert_refused(app, upstream, b"{}", "invalid_length", **extra)


def test_auth_replaces_client_value_and_keeps_both_out_of_record(app, upstream, monkeypatch):
    app.auth_env = "TEST_MODEL_AUTH"
    client, host = secrets.token_hex(), secrets.token_hex()
    monkeypatch.setenv(app.auth_env, host)
    status, _, _ = request(app, b"{}", HTTP_AUTHORIZATION=client)
    assert status == 200
    headers = upstream.return_value.request.call_args.kwargs["headers"]
    values = [value for key, value in headers.items() if key.lower() == "authorization"]
    matches = values == [f"Bearer {host}"]
    assert matches
    log = app.record.read_text()
    leaked = client in log or host in log
    assert not leaked


def test_missing_auth_refuses_even_with_client_header(app, upstream, monkeypatch):
    app.auth_env = "TEST_MODEL_AUTH"
    monkeypatch.delenv(app.auth_env, raising=False)
    assert_refused(app, upstream, b"{}", "auth_missing", 503, HTTP_AUTHORIZATION="client")
    assert json.loads(app.record.read_text())["verdict"] == "auth_missing"


def test_private_record_contains_only_metadata(app, upstream):
    body = b'{"prompt":"do not record this"}'
    start = time.time()
    assert request(app, body, QUERY_STRING="omit=yes")[0] == 200
    assert stat.S_IMODE(app.record.stat().st_mode) == 0o600
    app.record.chmod(0o644)
    assert request(app, b"not json")[0] == 400
    app.max_body = 1
    assert request(app, body)[0] == 413
    assert stat.S_IMODE(app.record.stat().st_mode) == 0o600
    passed, refused, large = map(json.loads, app.record.read_text().splitlines())
    assert start <= passed.pop("time") <= time.time()
    assert passed == {
        "build_id": "current",
        "method": "POST",
        "path": "/chat",
        "body_bytes": len(body),
        "body_sha256": sha256(body).hexdigest(),
        "verdict": "pass",
    }
    assert refused["verdict"] == "not_json"
    assert refused["body_sha256"] == sha256(b"not json").hexdigest()
    assert large["body_bytes"] == len(body)
    assert large["body_sha256"] is None
    assert large["verdict"] == "too_large"
    assert "not json" not in app.record.read_text()


def test_clean_record_requires_passes_for_this_build(app):
    from services.model_proxy import clean_record

    assert not clean_record(app.record, "current")
    app.record.touch()
    assert not clean_record(app.record, "current")
    assert request(app, b"{}")[0] == 200
    assert clean_record(app.record, "current")
    assert not clean_record(app.record, "missing")
    app.build_id = "other"
    assert request(app, b"invalid")[0] == 400
    assert clean_record(app.record, "current")
    assert not clean_record(app.record, "other")
    app.build_id = "current"
    assert request(app, b'{"type":"image"}')[0] == 400
    assert not clean_record(app.record, "current")


def test_clean_record_rejects_damaged_file(app):
    from services.model_proxy import clean_record

    assert request(app, b"{}")[0] == 200
    with app.record.open("a") as log:
        log.write('{"build_id":')
    assert not clean_record(app.record, "current")


def test_invalid_auth_cannot_reach_http_client(app, upstream, monkeypatch):
    app.auth_env = "TEST_MODEL_AUTH"
    monkeypatch.setenv(app.auth_env, secrets.token_hex() + "\n")
    assert_refused(app, upstream, b"{}", "auth_missing", 503)


def test_digest_read_failure_blocks_forwarding(app, upstream):
    app.picture_digests = Mock(side_effect=OSError)
    assert_refused(app, upstream, b"{}", "digests_unavailable", 503)
    assert json.loads(app.record.read_text())["verdict"] == "digests_unavailable"


def test_record_write_failure_blocks_forwarding(app, upstream):
    app.record.mkdir()
    assert_refused(app, upstream, b"{}", "record_unavailable", 503)


def test_in_memory_http_stream_uses_only_client_headers(app, upstream, monkeypatch):
    from http.client import HTTPResponse
    from wsgiref.simple_server import ServerHandler

    from services.model_proxy.proxy import _QuietHandler

    # wsgiref adds host environment variables to the WSGI request.
    monkeypatch.setattr(ServerHandler, "os_environ", {"HTTP_LOCAL_ONLY": "omit"})
    client = Mock()
    client.makefile.return_value = BytesIO(
        b"GET /a%2Fb?x=y HTTP/1.1\r\nHost: local.invalid\r\nAccept: application/x-ndjson\r\n\r\n"
    )
    model = Mock()
    model.makefile.return_value = BytesIO(
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n3\r\n{}\n\r\n3\r\n[]\n\r\n0\r\n\r\n"
    )
    response = HTTPResponse(model)
    response.begin()
    upstream.return_value.getresponse.return_value = response
    server = Mock(base_environ={})
    server.get_app.return_value = app
    _QuietHandler(client, ("localhost", 0), server)
    writes = [bytes(call.args[0]) for call in client.sendall.call_args_list]
    assert writes[-2:] == [b"{}\n", b"[]\n"]
    sent = upstream.return_value.request.call_args
    assert sent.args == ("GET", "/v1/a%2Fb?x=y")
    assert sent.kwargs["headers"]["Accept"] == "application/x-ndjson"
    assert "Local-Only" not in sent.kwargs["headers"]
