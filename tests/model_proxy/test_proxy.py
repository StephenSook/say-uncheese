"""Call the model proxy in memory and over loopback."""

import json
import os
import secrets
import stat
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
from io import BytesIO
from socketserver import ThreadingMixIn
from threading import Event
from unittest.mock import MagicMock, Mock
from wsgiref.simple_server import make_server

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


@pytest.fixture(autouse=True)
def check_stderr(monkeypatch, capsys):
    host = secrets.token_hex()
    monkeypatch.setenv("TEST_MODEL_AUTH", host)
    yield
    leaked = host in capsys.readouterr().err
    assert not leaked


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
    code = int(status[:3])
    if code >= 400 and app.auth_env:
        host = os.environ.get(app.auth_env, "").strip()
        leaked = bool(host) and host.encode() in data
        assert not leaked
    return code, dict(headers), data


def test_chat_preserves_bytes_and_headers(app, upstream):
    body = b'{ "messages": [{"role":"user","content":"hi","images":[]}]}\n'
    status, headers, _ = request(
        app,
        body,
        HTTP_HOST="local.invalid",
        HTTP_ACCEPT="text/event-stream",
        HTTP_CONNECTION="X-Local",
        HTTP_X_LOCAL="omit",
    )
    assert status == 200
    assert headers == {"Content-Type": "text/event-stream"}
    upstream.assert_called_once_with("model.invalid", 8443, timeout=10)
    upstream.return_value.sock.settimeout.assert_called_once_with(600)
    upstream.return_value.request.assert_called_once_with(
        "POST",
        "/v1/chat",
        body=body,
        headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
    )


def test_empty_request_and_checked_path(app, upstream):
    status, _, _ = request(app, REQUEST_METHOD="GET", PATH_INFO="/models/a-b", CONTENT_LENGTH="")
    assert status == 200
    sent = upstream.return_value.request.call_args
    assert sent.args == ("GET", "/v1/models/a-b")
    assert sent.kwargs["body"] == b""


@pytest.mark.parametrize("disconnect", [False, True])
def test_stream_reads_on_demand_and_closes(app, upstream, disconnect):
    conn = upstream.return_value
    response = conn.getresponse.return_value
    stream = iter(app({"REQUEST_METHOD": "GET", "PATH_INFO": "/events"}, Mock()))
    conn.getresponse.assert_called_once()
    response.getheaders.assert_called_once()
    response.read1.assert_not_called()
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
    if app.auth_env is None:
        app.auth_env = "TEST_MODEL_AUTH"
    status, headers, data = request(app, body, **extra)
    assert status == expected
    assert headers["Content-Type"] == "application/json"
    assert headers["Cache-Control"] == "no-store"
    error = json.loads(data)
    assert set(error) == {"error", "rule", "fix"}
    assert error["rule"] == rule
    assert error["error"] and error["fix"]
    upstream.assert_not_called()


@pytest.mark.parametrize("method", ["QUJD" * 75, "DELETE", "post"], ids=["long", "delete", "case"])
def test_method_refused_before_read(app, upstream, method):
    stream = BytesIO(b"{}")
    assert_refused(app, upstream, b"{}", "method", REQUEST_METHOD=method, **{"wsgi.input": stream})
    assert stream.tell() == 0
    row = json.loads(app.record.read_text())
    assert row["method"] is None
    assert row["body_sha256"] is None


@pytest.mark.parametrize("path", ["/", "/chat/", "/models/x:generateContent"])
def test_provider_path(app, upstream, path):
    method = "HEAD" if path == "/" else "POST"
    assert request(app, REQUEST_METHOD=method, PATH_INFO=path)[0] == 200
    assert upstream.return_value.request.call_args.args == (method, "/v1" + path)
    assert json.loads(app.record.read_text())["method"] == method


@pytest.mark.parametrize(
    "extra",
    [
        {"HTTP_USER_AGENT": "Z" * (60 * 1024)},
        {"HTTP_ACCEPT": "Z" * 257},
        {"CONTENT_TYPE": "text/\tplain"},
        {"HTTP_ACCEPT": "text/plain\x7f"},
        {"HTTP_USER_AGENT": "caf\xe9"},
        {"HTTP_AUTHORIZATION": "Z" * 257},
    ],
    ids=["large", "limit", "tab", "del", "non-ascii", "auth"],
)
def test_forwarded_header_limits(app, upstream, extra):
    status, _, data = request(app, **extra)
    assert status == 400
    assert json.loads(data)["rule"] == "header"
    upstream.assert_not_called()
    assert request(app, HTTP_USER_AGENT=" ~" * 128, HTTP_X_TRACE="Z" * 257)[0] == 200
    assert upstream.return_value.request.call_args.kwargs["headers"]["User-Agent"] == " ~" * 128


@pytest.mark.parametrize(
    "kind", ["image", "image_url", "input_image", "image_file", "file", "input_file", "document"]
)
def test_image_part(app, upstream, kind):
    body = json.dumps({"messages": [{"content": [{"type": kind}]}]}).encode()
    assert_refused(app, upstream, body, "image")


@pytest.mark.parametrize(
    ("body", "rule"),
    [
        (b'{"messages":[{"other":{"images":["x"]}}]}', "image"),
        (b'{"images":["x"],"images":[]}', "image"),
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


@pytest.mark.parametrize("form", ["raw", "escaped", "uppercase", "spaced"])
def test_registered_picture_digest(tmp_path, upstream, form):
    from services.model_proxy import ModelProxy

    digest = sha256(b"picture").hexdigest()
    registered = digest.upper() if form == "escaped" else digest
    app = ModelProxy(
        "https://model.invalid",
        record=tmp_path / "log",
        build_id="current",
        picture_digests=lambda: {registered},
        connection_factory=upstream,
    )
    if form == "escaped":
        value = "".join(f"\\u{ord(char):04x}" for char in digest)
    elif form == "uppercase":
        value = digest.upper()
    elif form == "spaced":
        value = " ".join(digest[i : i + 4].upper() for i in range(0, len(digest), 4))
    else:
        value = digest
    assert_refused(app, upstream, f'{{"before{value}after": 1}}'.encode(), "picture_digest")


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
    monkeypatch.setenv(app.auth_env, "  " + host + "  ")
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
    assert request(app, body)[0] == 200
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
    monkeypatch.setenv(app.auth_env, secrets.token_hex() + "\ninvalid")
    assert_refused(app, upstream, b"{}", "auth_missing", 503)


def test_digest_read_failure_blocks_forwarding(app, upstream):
    app.picture_digests = Mock(side_effect=OSError)
    assert_refused(app, upstream, b"{}", "digests_unavailable", 503)
    assert json.loads(app.record.read_text())["verdict"] == "digests_unavailable"


@pytest.mark.parametrize("stage", ["inspection", "connect"])
def test_closed_attempt_gets_no_late_rows(app, upstream, tmp_path, stage):
    record = tmp_path / "attempt.jsonl"
    record.touch()
    with ExitStack() as attempts:
        attempts.enter_context(app.record_attempt("helper", record))

        def close_attempt():
            attempts.close()
            before.append(record.read_bytes())
            # Even a new attempt using the same path must not inherit this request.
            attempts.enter_context(app.record_attempt("helper", record))
            if stage == "connect":
                raise ConnectionRefusedError
            return set()

        before = []
        if stage == "inspection":
            app.picture_digests = close_attempt
        else:
            upstream.return_value.connect.side_effect = close_attempt
        status, _, _ = request(app, b"{}", HTTP_X_WORKSHOP_HELPER="helper")

    rows = [json.loads(line) for line in app.record.read_text().splitlines()]
    if stage == "inspection":
        assert (status, rows[-1]["verdict"]) == (200, "pass")
        assert before == [b""]
    else:
        assert (status, rows[-1]["verdict"]) == (502, "upstream_error")
    assert [record.read_bytes()] == before


def test_record_write_failure_blocks_forwarding(app, upstream):
    app.record.mkdir()
    assert_refused(app, upstream, b"{}", "record_unavailable", 503)


@pytest.mark.parametrize("body", [b"{}", b'{"images":["blocked"]}'])
def test_attempt_write_failure_records_the_refusal(app, upstream, tmp_path, body):
    # A directory cannot accept a log row, even when the test runs as root.
    with app.record_attempt("helper-1", tmp_path):
        assert_refused(
            app, upstream, body, "record_unavailable", 503, HTTP_X_WORKSHOP_HELPER="helper-1"
        )
    row = json.loads(app.record.read_text())
    assert row["verdict"] == "record_unavailable"
    assert row["body_sha256"] == sha256(body).hexdigest()


def test_in_memory_http_stream_uses_only_client_headers(app, upstream, monkeypatch):
    from http.client import HTTPResponse
    from wsgiref.simple_server import ServerHandler

    from services.model_proxy.proxy import _QuietHandler

    # wsgiref adds host environment variables to the WSGI request.
    monkeypatch.setattr(ServerHandler, "os_environ", {"HTTP_LOCAL_ONLY": "omit"})
    client = Mock()
    client.makefile.return_value = BytesIO(
        b"GET /a/b HTTP/1.1\r\nHost: local.invalid\r\nAccept: application/x-ndjson\r\n"
        b"X-Trace: " + b"Z" * 256 + b"\r\n\r\n"
    )
    model = Mock()
    model.makefile.return_value = BytesIO(
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
        b"3\r\n{}\n\r\n3\r\n[]\n\r\n5\r\nnull\n\r\n0\r\n\r\n"
    )
    response = HTTPResponse(model)
    response.begin()
    upstream.return_value.getresponse.return_value = response
    server = Mock(base_environ={})
    server.get_app.return_value = app
    _QuietHandler(client, ("localhost", 0), server)
    writes = [bytes(call.args[0]) for call in client.sendall.call_args_list]
    assert writes[-3:] == [b"{}\n", b"[]\n", b"null\n"]
    sent = upstream.return_value.request.call_args
    assert sent.args == ("GET", "/v1/a/b")
    assert sent.kwargs["headers"]["Accept"] == "application/x-ndjson"
    assert "Local-Only" not in sent.kwargs["headers"]
    assert "X-Trace" not in sent.kwargs["headers"]


@pytest.fixture(scope="module")
def ordinary_chat():
    prompt = """Review the changes in each module. Explain what the caller sees.
Use the table to decide which tests to run. Include a link to the relevant guide.

| Module | Guide |
| --- | --- |
| Parser | https://example.org/docs/parser |
| Storage | https://example.org/docs/storage |

```python
def changed_files(rows):
    return [row.path for row in rows if row.changed]
```
"""
    for i in range(3):
        prompt += "Check commit " + sha256(str(i).encode()).hexdigest()[:40] + ".\n"
    for i in range(105):
        prompt += (
            f"\n## Review module {i}\n"
            "Read the test cases before editing. Look for a missing check on empty input. "
            "Keep existing callers working. Describe any change to the returned value. "
            "Use the sample above to list the files that changed.\n"
        )

    body = json.dumps({"messages": [{"role": "system", "content": prompt}]}).encode()
    return body.ljust(24 * 1024)


@pytest.mark.parametrize(
    ("payload", "rule"),
    [
        pytest.param("\n".join(["Z" * 76] * 4), "base64", id="lf"),
        pytest.param("\r\n".join(["Z" * 76] * 4), "base64", id="crlf"),
        pytest.param(r"\n".join(["Z" * 64] * 4), "base64", id="literal-lf"),
        pytest.param(r"\r\n".join(["Z" * 64] * 4), "base64", id="literal-crlf"),
        pytest.param("data:image/png;base64," + "\n".join(["Z" * 76] * 4), "base64", id="data"),
        pytest.param(["Z" * 255] * 2, "base64", id="parts"),
        pytest.param({"Z" * 240: ["Y" * 16]}, "base64", id="key-value"),
        pytest.param(" ".join(["Fa" * 8] * 16), "hex", id="hex-lines"),
        pytest.param(["FA" * 64, "ab" * 64], "hex", id="hex-leaves"),
        pytest.param([":".join(["ff"] * 64)] * 2, "hex", id="hex-parts"),
        pytest.param(":".join(["abcd" * 4] * 16), "hex", id="hex-groups"),
        pytest.param(":".join(["ff", "d8", "ff", "e0"] * 32), "hex", id="hex-colon"),
        pytest.param("-".join(["FA"] * 128), "hex", id="hex-dash"),
        pytest.param(".".join(["fa"] * 128), "hex", id="hex-dot"),
        pytest.param(", ".join(["0xFF"] * 128), "hex", id="hex-prefix"),
        pytest.param("%fA" * 86, "percent", id="percent"),
        pytest.param(list(range(256)), "bytes", id="array"),
        pytest.param(",".join(map(str, range(256))), "bytes", id="decimal"),
        pytest.param(" ".join(["123"] * 256), "bytes", id="decimal-spaces"),
    ],
)
def test_encoded_bytes_and_ordinary_chat(app, upstream, ordinary_chat, payload, rule):
    assert_refused(app, upstream, json.dumps({"content": payload}).encode(), rule)
    assert len(ordinary_chat) == 24 * 1024
    assert request(app, ordinary_chat)[0] == 200
    assert upstream.return_value.request.call_args.kwargs["body"] == ordinary_chat


@pytest.mark.parametrize(
    "payload",
    [
        "|".join(["fa"] * 128),
        ";".join(["fa"] * 128),
        " / ".join(["fa"] * 128),
        r"\xff" * 128,
        "0xFF" * 128,
        " ".join(["aB12"] * 64),
        " ".join(["abcd1234"] * 32),
        ["ff", "D8"] * 64,
    ],
    ids=["pipe", "semicolon", "gap", "escape", "prefix", "word", "double-word", "leaves"],
)
def test_hex_byte_groups(app, upstream, payload):
    assert_refused(app, upstream, json.dumps(payload).encode(), "hex")


@pytest.mark.parametrize(
    "payload",
    [
        list(range(-128, 128)),
        [255.0, 0] * 128,
        ";".join(["127"] * 256),
        "|".join(["255"] * 256),
        " ".join(["255.0"] * 256),
        ",".join(["-128"] + ["127"] * 255),
    ],
    ids=["signed", "float", "semicolon", "pipe", "dot-zero", "minus"],
)
def test_integral_bytes(app, upstream, payload):
    assert_refused(app, upstream, json.dumps(payload).encode(), "bytes")


def test_provider_chat_boundaries(app, upstream):
    ids = [sha256(bytes([i])).hexdigest()[:40] for i in range(7)]
    path = "/models/x:generateContent/"
    assert_refused(app, upstream, json.dumps("\n".join(ids)).encode(), "hex", PATH_INFO=path)
    samples = [
        "\n".join(ids[:6]),
        [f"f3a12bcd-a123-4bcd-8abc-{i:012x}" for i in range(7)],
        "\n".join(f"module_test_case_{i:03}" for i in range(10)),
        "## Review\nWhich tests pass?\n\n| Module | Result |\n| --- | --- |\n| Parser | Pass |",
    ]
    body = json.dumps({"messages": [{"role": "user", "content": s} for s in samples]}).encode()
    assert request(app, body, PATH_INFO=path)[0] == 200
    assert upstream.return_value.request.call_args.kwargs["body"] == body


@pytest.mark.parametrize(("part", "rule"), [("FA" * 32, "hex"), ("Z" * 64, "base64")])
def test_adjacent_text_parts(app, upstream, part, rule):
    parts = [{"type": "text", "text": part}, {"text": part, "type": "text"}] * 2
    body = json.dumps({"messages": [{"role": "user", "content": parts}]}).encode()
    assert_refused(app, upstream, body, rule)


def test_normal_chat_with_text_parts(app, upstream):
    parts = [{"type": "text", "text": word} for word in ("Please check ", "the next card.")]
    messages = [{"role": "user", "content": parts} for _ in range(100)]
    body = json.dumps({"messages": messages}).encode()
    assert request(app, body)[0] == 200
    assert upstream.return_value.request.call_args.kwargs["body"] == body


def test_run_boundaries_and_resets(app, upstream):
    assert_refused(app, upstream, json.dumps(["Z" * 240, "Z" * 16]).encode(), "base64")
    allowed = [
        "Z" * 240,
        "Z" * 15,
        "Z" * 240,
        None,
        "Z" * 240,
        "!",
        "Z" * 240,
        " ".join(["Y" * 15] * 20),
        "a" * 128 + " and " + "a" * 128,
        "%ff" * 85 + "!" + "%ff",
        list(range(255)),
        [0] * 255 + [True],
        [0] * 255 + [256],
        ",".join(["127"] * 255 + ["256"]),
        ",".join(["-129"] + ["127"] * 255),
        [0] * 255 + [-129],
        [0] * 255 + [1.5],
        "!!!!".join(["ff"] * 128),
        ["ff"] * 127,
        "ordinary words",
        ["ff"] * 127,
    ]
    assert request(app, json.dumps(allowed).encode())[0] == 200


@pytest.mark.parametrize(
    "name",
    [
        "Images",
        "image_url",
        "input_image",
        "inline_data",
        "inlineData",
        "file_data",
        "fileData",
        "file_id",
        "fileUri",
        "file_uri",
        "Type",
        "Image",
        "imageUrl",
        "IMAGE-DATA",
        "in-line_data",
        "file-data",
        "fileId",
        "file-uri",
        "inputImage",
    ],
)
def test_image_fields(app, upstream, name):
    body = json.dumps({"nested": [{name: "ImAgE" if name == "Type" else "x"}]}).encode()
    assert_refused(app, upstream, body, "image")
    empty = json.dumps({name: []}).encode()
    assert request(app, empty)[0] == 200


def test_query_is_refused(app, upstream):
    assert_refused(app, upstream, b"{}", "query", QUERY_STRING="data=" + "Z" * 256)
    assert json.loads(app.record.read_text())["path"] == "/chat"


@pytest.mark.parametrize(
    "path",
    [
        "/v1/../admin",
        "//x",
        "/./x",
        "https://example.org/x",
        "/a b",
        "/a%2Fb",
        "/",
        "/a//b",
        "/" + "a" * 201,
    ],
    ids=["parent", "double", "dot", "absolute", "space", "encoded", "root", "gap", "long"],
)
def test_bad_path_is_not_recorded_or_forwarded(app, upstream, path):
    assert_refused(app, upstream, b"", "path", PATH_INFO=path)
    assert json.loads(app.record.read_text())["path"] == ""
    allowed = "/" + "a" * 200
    assert request(app, PATH_INFO=allowed)[0] == 200
    assert upstream.return_value.request.call_args.args[1] == "/v1" + allowed


@pytest.mark.parametrize("path", [b"//x", b"/a%2Fb"])
def test_handler_checks_original_path(app, upstream, path):
    from services.model_proxy.proxy import _QuietHandler

    client = Mock()
    client.makefile.return_value = BytesIO(b"GET " + path + b" HTTP/1.1\r\nHost: local\r\n\r\n")
    server = Mock(base_environ={})
    server.get_app.return_value = app
    _QuietHandler(client, ("localhost", 0), server)
    upstream.assert_not_called()
    assert json.loads(app.record.read_text())["verdict"] == "path"


def test_client_authorization_and_header_allowlist(app, upstream):
    client = secrets.token_hex()
    status, _, _ = request(
        app,
        HTTP_AUTHORIZATION=client,
        HTTP_X_TRACE="Z" * 256,
        HTTP_COOKIE="Z" * 256,
        HTTP_ACCEPT="text/plain",
        HTTP_USER_AGENT="test",
        HTTP_X_OTHER="omit",
    )
    assert status == 200
    headers = upstream.return_value.request.call_args.kwargs["headers"]
    matches = headers.pop("Authorization", None) == client
    assert matches
    assert headers == {
        "Accept": "text/plain",
        "User-Agent": "test",
        "Content-Type": "application/json",
    }


def test_handler_keeps_upstream_error_private(app, upstream, capsys):
    from services.model_proxy.proxy import _QuietHandler

    app.auth_env = "TEST_MODEL_AUTH"
    host = os.environ[app.auth_env]
    upstream.return_value.getresponse.side_effect = TimeoutError(host)
    client = Mock()
    client.makefile.return_value = BytesIO(b"GET /chat HTTP/1.1\r\nHost: local\r\n\r\n")
    server = Mock(base_environ={})
    server.get_app.return_value = app
    _QuietHandler(client, ("localhost", 0), server)
    reply = b"".join(bytes(call.args[0]) for call in client.sendall.call_args_list)
    leaked = host in capsys.readouterr().err or host.encode() in reply
    assert not leaked
    assert reply.startswith(b"HTTP/1.0 502 ")


@pytest.mark.parametrize(
    "failure", ["attempt_after_connect_error", "workshop_after_success", "workshop_close"]
)
def test_late_record_failure_gives_one_refusal(app, upstream, tmp_path, monkeypatch, failure):
    from services.model_proxy import clean_record, proxy

    attempt = tmp_path / "attempt.jsonl"
    conn = upstream.return_value
    if failure == "attempt_after_connect_error":
        conn.connect.side_effect = ConnectionRefusedError
        broken = attempt
    else:
        broken = app.record
    open_record = proxy._open_record
    failure_hook = Mock(side_effect=OSError)

    @contextmanager
    def fail_once(path):
        fail = conn.connect.called and path == broken and not failure_hook.called
        with open_record(path) as log:
            if fail and failure != "workshop_close":
                log.write = failure_hook
            yield log
        if fail and failure == "workshop_close":
            failure_hook()

    monkeypatch.setattr(proxy, "_open_record", fail_once)
    with app.record_attempt("helper", attempt):
        status, _, data = request(app, b"{}", HTTP_X_WORKSHOP_HELPER="helper")
    assert status == 503
    assert json.loads(data)["rule"] == "record_unavailable"
    failure_hook.assert_called_once()
    conn.close.assert_called_once()
    if broken == app.record:
        conn.getresponse.return_value.close.assert_called_once()
        conn.getresponse.return_value.read1.assert_not_called()
    rows = [json.loads(line) for line in app.record.read_text().splitlines()]
    assert [row["verdict"] for row in rows] == ["record_unavailable"]
    assert not clean_record(app.record, app.build_id)
    assert not attempt.read_bytes()


@pytest.mark.parametrize("stage", ["connect", "tls", "request", "status"])
def test_upstream_failure(app, upstream, stage):
    from ssl import SSLError

    from services.model_proxy import clean_record

    app.auth_env = "TEST_MODEL_AUTH"
    conn = upstream.return_value
    host = os.environ[app.auth_env]
    if stage == "connect":
        conn.connect.side_effect = ConnectionRefusedError(host)
    elif stage == "tls":
        conn.connect.side_effect = SSLError(host)
    elif stage == "request":
        conn.request.side_effect = TimeoutError(host)
    else:
        conn.getresponse.side_effect = HTTPException(host)
    status, headers, data = request(app, b"{}")
    assert status == 502
    assert headers["Cache-Control"] == "no-store"
    assert headers["Content-Type"] == "application/json"
    assert json.loads(data) == {
        "error": "upstream unavailable",
        "rule": None,
        "fix": "Retry in a few seconds.",
    }
    conn.close.assert_called_once()
    rows = [json.loads(line) for line in app.record.read_text().splitlines()]
    assert [row["verdict"] for row in rows] == ["upstream_error"]
    assert not clean_record(app.record, app.build_id)
    conn.connect.side_effect = conn.request.side_effect = conn.getresponse.side_effect = None
    assert request(app, b"{}")[0] == 200
    assert clean_record(app.record, app.build_id)
    assert request(app, b"invalid")[0] == 400
    assert not clean_record(app.record, app.build_id)


def test_configured_timeouts_and_close_before_read(tmp_path, upstream):
    from services.model_proxy import ModelProxy

    app = ModelProxy(
        "https://model.invalid",
        record=tmp_path / "log",
        build_id="current",
        connect_timeout=3,
        read_timeout=45,
        connection_factory=upstream,
    )
    stream = app({"REQUEST_METHOD": "GET", "PATH_INFO": "/events"}, Mock())
    upstream.assert_called_once_with("model.invalid", None, timeout=3)
    conn = upstream.return_value
    conn.sock.settimeout.assert_called_once_with(45)
    stream.close()
    conn.getresponse.return_value.close.assert_called_once()
    conn.close.assert_called_once()


@pytest.mark.live
def test_loopback_ndjson(tmp_path):
    from services.model_proxy.proxy import ModelProxy, _QuietHandler

    chunks = [b'{"i":1}\n', b'{"i":2}\n', b'{"i":3}\n']
    received = [Event() for _ in chunks]
    seen = []

    def model(environ, start_response):
        seen.append(environ.get("HTTP_X_TRACE"))
        start_response("200 OK", [("Content-Type", "application/x-ndjson")])
        for chunk, event in zip(chunks, received, strict=True):
            yield chunk
            if not event.wait(5):
                return

    host = "127.0.0.1"
    with make_server(host, 0, model, handler_class=_QuietHandler) as origin:
        app = ModelProxy(
            f"http://{host}:{origin.server_port}", record=tmp_path / "log", build_id="current"
        )
        with (
            make_server(host, 0, app, handler_class=_QuietHandler) as proxy,
            ThreadPoolExecutor(2) as pool,
        ):
            origin.timeout = proxy.timeout = 5
            servers = [pool.submit(server.handle_request) for server in (origin, proxy)]
            client = HTTPConnection(host, proxy.server_port, timeout=5)
            try:
                client.request("GET", "/chat", headers={"X-Trace": "Z" * 256})
                with client.getresponse() as response:
                    assert response.status == 200
                    for chunk, event in zip(chunks, received, strict=True):
                        assert response.readline() == chunk
                        event.set()
                    assert response.read() == b""
            finally:
                client.close()
                for event in received:
                    event.set()
            for server in servers:
                server.result()
    assert seen == [None]


CHAT = "/chat/completions"
BODY = b'{ "extra":{"model":"first"}, "model" : "first", "n":1.20, "text":"private" }\n'


def chat(app, body=BODY, **extra):
    return request(app, body, PATH_INFO=CHAT, **extra)


def replies(upstream, *results):
    from copy import deepcopy

    connections = []
    for status in results:
        conn = deepcopy(upstream.return_value)
        response = conn.getresponse.return_value
        if status is ConnectionRefusedError:
            conn.connect.side_effect = status
        elif status is TimeoutError:
            conn.getresponse.side_effect = status
        else:
            response.status = status
            response.getheaders.return_value.append(("X-Origin", str(status)))
            response.read1.side_effect = [f"reply {status}".encode(), b""]
        connections.append(conn)
    upstream.side_effect = connections
    return connections


def models(connections):
    return [json.loads(c.request.call_args.kwargs["body"])["model"] for c in connections]


@pytest.fixture
def hosted(tmp_path, upstream, monkeypatch):
    from services.model_proxy import ModelProxy

    app = ModelProxy(
        "https://model.invalid",
        record=tmp_path / "requests",
        build_id="current",
        connection_factory=upstream,
        fallbacks=("second",),
        primary_model="first",
        auth_env="TEST_MODEL_AUTH",
        clock=Mock(return_value=0),
    )
    app.pause = Mock()
    monkeypatch.setattr("services.model_proxy.proxy.time.sleep", app.pause)
    return app


@pytest.mark.parametrize("status", [400, 402, 404, 408, 409, 425, 429, 500, 599])
def test_switch_before_stream(hosted, upstream, status):
    from services.model_proxy import clean_record

    hosted.picture_digests = Mock(return_value=set())
    first, second = replies(upstream, status, 200)
    assert chat(hosted)[0] == 200
    hosted.picture_digests.assert_called_once()
    assert first.request.call_args.kwargs["body"] == BODY
    assert second.request.call_args.kwargs["body"] == BODY.replace(b': "first"', b': "second"')
    assert first.request.call_args.kwargs["headers"] == second.request.call_args.kwargs["headers"]
    first.getresponse.return_value.read1.assert_not_called()
    for conn in (first, second):
        conn.close.assert_called_once()
        conn.getresponse.return_value.close.assert_called_once()
    assert (2,) not in [c.args for c in hosted.pause.call_args_list]
    log = hosted.record.read_text()
    if any(s in log for s in ("private", "reply", "X-Origin", os.environ[hosted.auth_env])):
        pytest.fail("Private data in model record")
    row = json.loads(log)
    assert row["body_sha256"] == sha256(BODY).hexdigest()
    assert row["tries"] == [
        {"model": "first", "status": status},
        {"model": "second", "status": 200},
    ]
    assert row["verdict"] == "pass" and clean_record(hosted.record, hosted.build_id)


@pytest.mark.parametrize("error", [ConnectionRefusedError, TimeoutError])
def test_silent_or_refused_host(tmp_path, upstream, error):
    from services.model_proxy import ModelProxy

    app = ModelProxy(
        "https://model.invalid",
        record=tmp_path / "requests",
        build_id="current",
        connection_factory=upstream,
        fallbacks=["second"],
        header_timeout=3,
        read_timeout=31,
    )
    first, last = replies(upstream, error, 200)
    assert chat(app)[0] == 200
    first.close.assert_called_once()
    if error is TimeoutError:
        first.sock.settimeout.assert_called_with(3)
    last.sock.settimeout.assert_called_once_with(31)
    assert json.loads(app.record.read_text())["tries"][0] == {"model": "other", "status": None}


@pytest.mark.parametrize("status", [401, 403, 422, 302])
def test_terminal_status_stops_even_after_temporary_error(hosted, upstream, status):
    hosted.fallbacks = ("second", "third")
    replies(upstream, 500, status)
    assert chat(hosted)[0] == status
    assert upstream.call_count == 2
    assert (2,) not in [c.args for c in hosted.pause.call_args_list]


def test_stream_failure_never_replays(hosted, upstream):
    from unittest.mock import call

    (conn,) = replies(upstream, 200)
    response = conn.getresponse.return_value
    response.read1.side_effect = [b"x", ConnectionResetError]
    with pytest.raises(ConnectionResetError):
        chat(hosted)
    assert conn.sock.settimeout.call_args_list == [call(30), call(600)]
    assert upstream.call_count == 1
    response.close.assert_called_once()
    conn.close.assert_called_once()


def test_retry_only_temporary_failures_and_return_last_answer(hosted, upstream):
    hosted.fallbacks = ("first", "second", "second", "third", "fourth")
    conns = replies(upstream, 429, 402, 500, 409, 425, TimeoutError)
    assert chat(hosted) == (
        425,
        {"Content-Type": "text/event-stream", "X-Origin": "425"},
        b"reply 425",
    )
    assert models(conns) == ["first", "second", "third", "fourth", "first", "third"]
    # Every thread shares this clock. Count only the proxy's own pause.
    assert [c.args for c in hosted.pause.call_args_list].count((2,)) == 1
    for conn in conns:
        conn.close.assert_called_once()
    row = json.loads(hosted.record.read_text())
    assert [t["status"] for t in row["tries"]] == [429, 402, 500, 409, 425, None]
    assert row["verdict"] == "pass"


@pytest.mark.parametrize("status", [408, 425, 429, 503, ConnectionRefusedError, TimeoutError])
def test_only_one_extra_pass(hosted, upstream, status):
    conns = replies(upstream, status, status, status, status)
    answer = chat(hosted)[0]
    assert upstream.call_count == 4
    # Every thread shares this clock. Count only the proxy's own pause.
    assert [c.args for c in hosted.pause.call_args_list].count((2,)) == 1
    row = json.loads(hosted.record.read_text())
    if isinstance(status, int):
        assert answer == status and row["verdict"] == "pass"
    else:
        assert answer == 502 and row["verdict"] == "upstream_error"
    if status is TimeoutError:
        assert [c.sock.settimeout.call_args.args[0] for c in conns] == [30, 600, 30, 600]


def test_failed_host_moves_last_until_expiry_or_success(hosted, upstream):
    conns = replies(upstream, 400, 200, 200, 400, 400, 400, 200, 400, 200, 200)
    assert chat(hosted)[0] == 200
    hosted.clock.return_value = 119
    assert chat(hosted)[0] == 200
    hosted.clock.return_value = 120
    assert chat(hosted)[0] == 400
    assert (2,) not in [c.args for c in hosted.pause.call_args_list]
    hosted.clock.return_value = 240
    assert chat(hosted)[0] == 200
    assert chat(hosted)[0] == 200
    assert chat(hosted)[0] == 200
    assert models(conns) == [
        "first",
        "second",
        "second",
        "first",
        "second",
        "first",
        "second",
        "second",
        "first",
        "first",
    ]


def test_silent_host_stays_last_longer_than_one_that_answers(hosted, upstream):
    # A refusal costs a fraction of a second. A silent host costs the whole wait,
    # so going back to it every two minutes would stall the helpers again and again.
    conns = replies(upstream, TimeoutError, 200, 200, 200)
    assert chat(hosted)[0] == 200
    hosted.clock.return_value = 599
    assert chat(hosted)[0] == 200
    hosted.clock.return_value = 600
    assert chat(hosted)[0] == 200
    assert models(conns) == ["first", "second", "second", "first"]


def test_concurrent_tries_are_private(hosted, upstream):
    from threading import Barrier

    both = Barrier(2)
    conns = replies(upstream, 400, 402, 200, 200)
    for conn in conns[:2]:
        conn.connect.side_effect = lambda: both.wait(timeout=3)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: chat(hosted)[0], range(2)))
    assert results == [200, 200]
    rows = [json.loads(line)["tries"] for line in hosted.record.read_text().splitlines()]
    assert [[a["model"] for a in t] for t in rows] == [["first", "second"]] * 2
    assert sorted([a["status"] for a in t] for t in rows) == [[400, 200], [402, 200]]


@pytest.mark.parametrize("field", [{"image": "blocked"}, {"data": list(range(256))}])
def test_fallback_never_forwards_refused_body(hosted, upstream, field):
    assert chat(hosted, json.dumps({"model": "first", **field}).encode())[0] == 400
    upstream.assert_not_called()
    assert json.loads(hosted.record.read_text())["tries"] == []


def test_no_fallback_preserves_bytes_and_timeout(app, upstream):
    (conn,) = replies(upstream, 429)
    assert chat(app)[0] == 429
    conn.sock.settimeout.assert_called_once_with(600)
    assert conn.request.call_args.kwargs["body"] == BODY
    assert json.loads(app.record.read_text())["tries"] == [{"model": "other", "status": 429}]


def test_switch_only_for_chat_object_with_string_model(hosted, upstream):
    conns = replies(upstream, 429, 400, 200)
    assert request(hosted, PATH_INFO="/models", REQUEST_METHOD="GET")[0] == 429
    assert (2,) not in [c.args for c in hosted.pause.call_args_list]
    escaped = b'{"m\\u006fdel":"first","model2":"first"}'
    assert chat(hosted, escaped)[0] == 200
    assert conns[-1].request.call_args.kwargs["body"] == escaped.replace(b"first", b"second", 1)


@pytest.mark.parametrize("fallbacks", [("second",), ()])
@pytest.mark.parametrize(
    "body",
    [
        b'{"model":"client-choice"}',
        b'{"model":"First"}',
        b'{"model":"first","model":"client-choice"}',
        b'{"model":"client-choice","model":"first"}',
        b'{"model":"first","Model":"client-choice"}',
        b'{"MODEL":"client-choice","model":"first"}',
        b'{"model":"first","models":["client-choice"]}',
        b'{"model":"first","fallbacks":["client-choice"]}',
        b'{"model":"first","route":"fallback"}',
        b'[{"model":"first"}]',
        b'{"model":3}',
        b'{"nested":{"model":"first"}}',
        b"",
    ],
)
def test_only_a_configured_model_reaches_the_host(hosted, upstream, body, fallbacks):
    # Every request spends the host's credit, so the caller does not choose the model.
    hosted.fallbacks = fallbacks
    assert_refused(hosted, upstream, body, "model", PATH_INFO=CHAT)
    row = json.loads(hosted.record.read_text())
    assert row["verdict"] == "model" and row["tries"] == []
    assert "client-choice" not in json.dumps(row)


@pytest.mark.parametrize("model", [None, ""])
def test_a_host_key_needs_a_named_model(tmp_path, model):
    from services.model_proxy import ModelProxy

    settings = dict(record=tmp_path / "requests", build_id="current", primary_model=model)
    with pytest.raises(ValueError, match="Name the model"):
        ModelProxy("https://model.invalid", auth_env="TEST_MODEL_AUTH", **settings)


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", CHAT + "/"),
        ("POST", "/Chat/Completions"),
        ("POST", "/v1" + CHAT),
        ("POST", "/completions"),
        ("POST", "/responses"),
        ("POST", "/messages"),
        ("POST", "/embeddings"),
        ("POST", "/models"),
        ("GET", CHAT),
        ("GET", "/models/first"),
        ("GET", "/keys"),
        ("HEAD", "/"),
    ],
)
def test_the_host_key_travels_only_to_the_two_paths_a_helper_needs(hosted, upstream, method, path):
    body = b"" if method == "HEAD" else BODY
    assert_refused(hosted, upstream, body, "keyed_path", PATH_INFO=path, REQUEST_METHOD=method)
    hosted.auth_env = None  # A route with no key, such as local Ollama, keeps its own paths.
    replies(upstream, 200)
    assert request(hosted, body, PATH_INFO=path, REQUEST_METHOD=method)[0] == 200


def test_unwritable_record_stops_fallback(hosted, upstream, tmp_path):
    with hosted.record_attempt("helper", tmp_path):
        assert chat(hosted, HTTP_X_WORKSHOP_HELPER="helper")[0] == 503
    upstream.assert_not_called()
    assert json.loads(hosted.record.read_text())["tries"] == []


def test_same_body_bytes_with_big_endian_json(hosted, upstream):
    import codecs

    body = codecs.BOM_UTF16_BE + BODY.decode().encode("utf-16-be")
    first, second = replies(upstream, 400, 200)
    assert chat(hosted, body)[0] == 200
    assert first.request.call_args.kwargs["body"] == body
    expected = BODY.replace(b': "first"', b': "second"')
    assert second.request.call_args.kwargs[
        "body"
    ] == codecs.BOM_UTF16_BE + expected.decode().encode("utf-16-be")
