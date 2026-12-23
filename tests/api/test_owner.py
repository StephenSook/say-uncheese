"""Exercise owner uploads with synthetic pixels and a private record per room."""

import json
import logging
import os
import secrets
import socket
import struct
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from PIL import Image, ImageCms, PngImagePlugin

from services.api import images
from services.api.app import ApiApp
from services.api.session import Sessions
from services.model_proxy import ModelProxy
from services.workshop.config import Config
from services.workshop.live import LiveEnvironment, _check_ready
from services.workshop.service import Workshops
from tests.api.test_app import ORIGIN, ROOT, call, workshop
from tests.api.test_images import PNG, SIGNATURE, chunk, header
from tests.web.scripted_api import make_app
from tests.workshop.doubles import RecordingEnvironment
from tests.workshop.test_ready_room import Factory, spare
from tests.workshop.test_service import HELPERS, PLAIN, drafts

OWNER = "/v1/owner/workshops"
FILE = "SAY_UNCHEESE_OWNER_TOKEN_FILE"
ROUTES = "SAY_UNCHEESE_OWNER_ROUTES"
PASS = dict(method="POST", path="/chat/completions", build_id="current", verdict="pass")


@pytest.fixture
def credential(tmp_path, monkeypatch, caplog):
    secret = secrets.token_urlsafe(32)
    path = tmp_path / "digest"
    path.write_text(sha256(secret.encode()).hexdigest())
    monkeypatch.setenv(FILE, str(path))
    monkeypatch.delenv(ROUTES, raising=False)
    serve = ApiApp.__call__

    def checked(app, environ, start_response):
        stream = serve(app, environ, start_response)

        def parts():
            with closing(stream):
                for part in stream:
                    if secret.encode() in part:
                        pytest.fail("Owner credential in response.")
                    yield part

        return parts()

    monkeypatch.setattr(ApiApp, "__call__", checked)
    yield secret
    if any(secret in rec.getMessage() for rec in caplog.get_records("call")):
        pytest.fail("Owner credential in log.")


def open_owner(app, credential):
    _, data = call(
        app, "POST", OWNER, 201, auth="Bearer " + credential, body=b'{"sender_name":"x"}'
    )
    return ROOT + "/" + data["workshop_id"], "Bearer " + data["token"]


def upload(app, session, data=PNG, media="image/png", status=200, **kwargs):
    base, auth = session
    return call(
        app, "POST", base + "/photo", status, auth=auth, body=data, CONTENT_TYPE=media, **kwargs
    )[1]


def events(app, session):
    base, auth = session
    _, stream = call(app, "GET", base + "/events?wait=0", auth=auth)
    return [(row["name"], row["data"]) for row in map(json.loads, stream)]


@pytest.mark.parametrize(
    "mode",
    ["unset", "missing", "directory", "short", "upper", "newline", "symlink", "hardlink"],
)
def test_off_hides_both_paths(mode, credential, tmp_path, monkeypatch):
    app = make_app()
    base, auth = open_owner(app, credential)
    path = tmp_path / "digest"
    if mode == "unset":
        monkeypatch.delenv(FILE)
    elif mode == "missing":
        monkeypatch.setenv(FILE, str(tmp_path / "missing"))
    elif mode == "directory":
        monkeypatch.setenv(FILE, str(tmp_path))
    elif mode == "symlink":
        real = tmp_path / "real"
        path.rename(real)
        path.symlink_to(real)
    elif mode == "hardlink":
        os.link(path, tmp_path / "second")
    else:
        path.write_text({"short": "ab", "upper": "A" * 64, "newline": "a" * 64 + "\n"}[mode])
    for method in ("POST", "OPTIONS", "GET"):
        for target, token in [(OWNER, "Bearer " + credential), (base + "/photo", auth)]:
            opts = dict(auth=token, HTTP_ORIGIN=ORIGIN)
            assert call(app, method, target, 404, **opts) == call(
                app, method, "/unknown", 404, **opts
            )


def test_owner_access_and_privacy(credential, caplog, capsys):
    caplog.set_level(logging.DEBUG)
    app = make_app()
    visitor = workshop(app)
    unknown = call(app, "POST", "/unknown", 404)[1]
    for auth in (None, "Bearer " + secrets.token_urlsafe(), visitor[1], "Basic " + credential):
        assert call(app, "POST", OWNER, 404, auth=auth)[1] == unknown
    assert upload(app, visitor, status=404) == unknown
    elevated = "Bearer " + app.sessions.owner_token(visitor[0].split("/")[-1])
    assert upload(app, (visitor[0], elevated), status=404) == unknown
    call(app, "POST", ROOT, 400, body=b'{"owner": true}')
    call(app, "POST", OWNER, 400, auth="Bearer " + credential, body=b'{"owner": true}')
    session = open_owner(app, credential)
    base, auth = session
    for path in (OWNER, base + "/photo"):
        call(app, "OPTIONS", path, 204, HTTP_ORIGIN=app.page_origins[0])
    for other in (None, visitor[1], "Bearer " + credential):
        assert upload(app, (base, other), status=404) == unknown
    call(app, "POST", base + "/picture", 404, auth=auth, body=PNG, CONTENT_TYPE="image/png")
    result = upload(app, session)
    log = events(app, session)
    receipt = call(app, "GET", base + "/receipt", auth=auth)[1]
    assert receipt["sender_name"] == "x"
    assert log == [
        ("owner.started", {}),
        ("owner.model_check", {"passed": True, "model": "scripted", "elapsed_ms": 0}),
        ("owner.photo_accepted", {"width": 1, "height": 1}),
    ]
    output = repr((session, result, log, receipt, unknown, caplog.text, capsys.readouterr()))
    if credential in output or auth[7:] in repr((result, log, receipt, caplog.text)):
        pytest.fail("A credential appeared in public output.")


def jpeg():
    image = Image.linear_gradient("L").resize((43, 29)).convert("RGB")
    exif = Image.Exif()
    exif[274] = 6
    exif[34853] = {1: "N", 2: (1, 2, 3)}
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    out = BytesIO()
    image.save(out, "JPEG", exif=exif, comment=b"private", icc_profile=profile)
    return out.getvalue()


def chunks(png):
    assert png.startswith(SIGNATURE)
    pos = len(SIGNATURE)
    kinds = set()
    while pos < len(png):
        size, kind = struct.unpack_from(">I4s", png, pos)
        kinds.add(kind)
        pos += size + 12
    assert pos == len(png)
    return kinds


def check_pixels(app, session, expected):
    png = app.service.workshops[session[0].split("/")[-1]].picture
    assert chunks(png) == {b"IHDR", b"IDAT", b"IEND"}
    with Image.open(BytesIO(png)) as image:
        assert image.mode == "RGB" and image.size == expected.size
        assert image.tobytes() == expected.tobytes()
        assert not image.info and not image.getexif()


def test_jpeg_orientation_and_metadata(credential):
    data = jpeg()
    with Image.open(BytesIO(data)) as source:
        assert source.getexif().get_ifd(34853)[1] == "N"
        assert source.getexif()[274] == 6 and source.info["icc_profile"] and source.info["comment"]
        expected = source.transpose(Image.Transpose.ROTATE_270)
    app = make_app()
    session = open_owner(app, credential)
    upload(app, session, data, "image/jpeg")
    check_pixels(app, session, expected)
    assert events(app, session)[-1][1] == {"width": 29, "height": 43}


def test_png_metadata(credential):
    image = Image.linear_gradient("L").convert("RGB")
    info = PngImagePlugin.PngInfo()
    info.add_text("comment", "private")
    info.add_itxt("XML:com.adobe.xmp", "private")
    info.add_text("notes", "private", zip=True)
    exif = Image.Exif()
    exif[274] = 1
    out = BytesIO()
    image.save(out, "PNG", pnginfo=info, exif=exif)
    raw = out.getvalue()
    data = raw[:33] + chunk(b"tIME", struct.pack(">H5B", 2000, 1, 1, 0, 0, 0)) + raw[33:]
    assert {b"tEXt", b"iTXt", b"zTXt", b"tIME", b"eXIf"} <= chunks(data)
    app = make_app()
    session = open_owner(app, credential)
    upload(app, session, data)
    check_pixels(app, session, image)


def test_large_jpeg_fits_worker_frame(credential):
    from services.worker.protocol import frame

    jpeg = BytesIO()
    Image.effect_noise((3000, 1500), 90).convert("RGB").save(jpeg, "JPEG")
    assert jpeg.tell() <= images.MAX_PHOTO_BYTES
    original = BytesIO()
    with Image.open(jpeg) as source:
        source.save(original, "PNG")
    assert original.tell() > images.MAX_BYTES
    data, size = images.photo_png(jpeg.getvalue(), "image/jpeg")
    assert size == (1262, 631)
    assert len(data) <= images.MAX_BYTES
    assert frame(data)[4:] == images.validate_png(data)
    app = make_app()
    session = open_owner(app, credential)
    with patch.object(images, "MAX_BYTES", len(data) - 1):
        error = upload(app, session, jpeg.getvalue(), "image/jpeg", status=400)
        assert error["fix"] == "The new PNG is too large. Reduce the photo size."
    upload(app, session, jpeg.getvalue(), "image/jpeg")
    assert events(app, session)[-1][1] == {"width": 1262, "height": 631}


def test_bad_photos_and_shared_decode_slots(credential):
    app = make_app()
    session = open_owner(app, credential)
    with patch.object(Image.Image, "load", side_effect=AssertionError) as load:
        upload(app, session, SIGNATURE + header(4097, 1), status=400)
        upload(app, session, SIGNATURE + header(1, 4097), status=400)
        load.assert_not_called()
    with patch.object(images._DECODE_SLOTS, "acquire", return_value=False) as acquire:
        upload(app, session, status=503)
        acquire.assert_called_once()
    out = BytesIO()
    first = Image.new("RGB", (2, 3))
    first.save(out, "PNG", save_all=True, append_images=[Image.new("RGB", (2, 3), "red")])
    for data, media in [
        (out.getvalue(), "image/png"),
        (jpeg()[:-2], "image/jpeg"),
        (PNG[:-1], "image/png"),
        (PNG, "image/jpeg"),
        (PNG, "image/gif"),
        (b"", "image/png"),
    ]:
        upload(app, session, data, media, 400)
    with patch.object(Image, "open") as decode:
        upload(app, session, status=400, CONTENT_LENGTH=str(8 * 1024 * 1024 + 1))
        decode.assert_not_called()
    upload(app, session)


@pytest.fixture
def api(tmp_path, credential):
    config = Config(tmp_path / "origin", "picture.example.org", tmp_path / "rooms", workshops_max=2)

    def factory(wid, path):
        env = RecordingEnvironment(HELPERS, PNG, PLAIN, [{"event": "takeback.committed"}])
        env.factory(wid, path)
        env.settings = SimpleNamespace(
            model_route=SimpleNamespace(provider_id="ollama"), build_id=PASS["build_id"]
        )
        env.proxy = ModelProxy(
            "http://127.0.0.1", record=path.parent / "model-requests.jsonl", build_id="current"
        )
        env.owner_ready = lambda: LiveEnvironment.owner_ready(env)
        return env

    with closing(Workshops(config, factory)) as rooms:
        app = ApiApp(rooms, Sessions(secrets.token_bytes(32)), ORIGIN)
        session = open_owner(app, credential)
        yield app, session, rooms._room(session[0].split("/")[-1])


def test_running_route_and_owner_loop(api, credential, monkeypatch, caplog):
    app, session, room = api
    env = room.env
    env.proxy.record.write_text(json.dumps(PASS) + "\n")
    env.settings.model_route.provider_id = "requesty"
    for routes in (None, "", "requesty-other,ollama"):
        if routes is not None:
            monkeypatch.setenv(ROUTES, routes)
        refused = upload(app, session, status=409)
        assert "route" in refused["fix"]
        assert events(app, session)[-1] == ("owner.photo_refused", {"reason": "route"})
        assert not room.origin_id
    monkeypatch.setenv(ROUTES, "ollama, requesty")
    result = upload(app, session, jpeg(), "image/jpeg")
    path = app.service.origin._path(result["asset_id"])
    assert chunks(path.read_bytes()) == {b"IHDR", b"IDAT", b"IEND"}
    base, auth = session
    call(app, "POST", base + "/grant", auth=auth)
    drafts(room.log)
    call(app, "POST", base + "/takeback", auth=auth)
    receipt = call(app, "GET", base + "/receipt", auth=auth)[1]
    assert receipt["state"] == "done" and receipt["K"] == receipt["N"] > 0
    assert (
        "take_back",
        sha256(path.read_bytes()).hexdigest(),
        room.origin_id,
        HELPERS,
    ) in env.calls
    if credential in repr((result, refused, events(app, session), receipt, caplog.text)):
        pytest.fail("Owner credential made it into workshop output.")
    app.service.close()
    assert not path.exists()


def test_own_record_only_and_capacity(api, credential):
    app, session, room = api
    other = open_owner(app, credential)
    call(app, "POST", OWNER, 503, auth="Bearer " + credential)
    room.env.proxy.record.write_text(json.dumps(PASS) + "\n")
    upload(app, other, status=409)
    upload(app, session)


def test_warm_room_becomes_owner_only_at_admission(tmp_path, credential):
    config = Config(tmp_path / "origin", "picture.example.org", tmp_path / "rooms", ready_room=True)
    with closing(Workshops(config, Factory())) as rooms:
        room = spare(rooms)
        room.env.owner_ready.return_value = (True, "")
        room.env.open_chat.return_value = None
        app = ApiApp(rooms, Sessions(secrets.token_bytes(32)), ORIGIN)
        session = open_owner(app, credential)
        assert events(app, session) == [
            ("owner.started", {}),
            ("owner.model_check", {"passed": True, "model": "scripted", "elapsed_ms": 0}),
        ]
        room.env.owner_model_check.assert_called_once()
        upload(app, session)
        room.env.owner_ready.assert_called_once()


@pytest.mark.parametrize("link", ["symlink", "hardlink"])
def test_record_cannot_borrow_a_different_file(api, link):
    app, session, room = api
    path = room.env.proxy.record
    other = path.with_name("other.jsonl")
    other.write_text(json.dumps(PASS))
    if link == "symlink":
        path.symlink_to(other)
    else:
        path.hardlink_to(other)
    upload(app, session, status=409)


def test_large_upload_receives_json_error(credential):
    from services.api.app import _QuietHandler, _ThreadedServer

    app = make_app()
    base, auth = open_owner(app, credential)
    address = ("127.0.0.1", 0)
    with _ThreadedServer(address, _QuietHandler, bind_and_activate=False) as server:
        server.server_name, server.server_port = address
        server.setup_environ()
        server.set_app(app)
        with closing(HTTPConnection(*address)) as client:
            client.sock, peer = socket.socketpair()
            client.sock.settimeout(5)
            server.process_request(peer, address)
            headers = {"Authorization": auth, "Content-Type": "image/png"}
            client.request("POST", base + "/photo", bytes(8 * 1024 * 1024 + 1), headers)
            with client.getresponse() as response:
                assert response.status == 400 and "8 MiB" in json.load(response)["fix"]


def test_expanded_png_limit(api):
    app, session, room = api
    room.env.proxy.record.write_text(json.dumps(PASS))
    app.service.origin.max_bytes = 1
    upload(app, session, status=400)
    assert not room.origin_id


def test_clean_record(api):
    app, session, room = api
    path = room.env.proxy.record
    good = json.dumps(PASS).encode() + b"\n"
    ambiguous = b'{"verdict":"blocked",' + good[1:]
    for data in (None, b"", good + b"broken", good + b"\xff", good + b"[]\n", ambiguous):
        if data is not None:
            path.write_bytes(data)
        upload(app, session, status=409)
    for change in (
        {"method": "GET"},
        {"path": "/other"},
        {"path": "/api/chat"},
        {"verdict": "upstream_error"},
        {"verdict": "blocked"},
        {"build_id": "previous"},
    ):
        prefix = b"" if {"method", "path"} & change.keys() else good
        path.write_bytes(prefix + json.dumps(PASS | change).encode() + b"\n")
        upload(app, session, status=409)
    path.unlink()
    path.mkdir()
    upload(app, session, status=409)
    path.rmdir()
    path.write_bytes(good * 2)
    upload(app, session)


@pytest.mark.parametrize(
    ("arguments", "fields", "calls", "choices", "passed"),
    [
        ("{}", {"type": "function"}, 1, 1, True),
        (" { } ", {}, 1, 1, True),
        ("not JSON", {}, 1, 1, False),
        ('{"unexpected":true}', {}, 1, 1, False),
        ('{"key":1,"key":2}', {}, 1, 1, False),
        ("[]", {}, 1, 1, False),
        ({}, {}, 1, 1, False),
        ("", {}, 1, 1, False),
        (None, {}, 1, 1, False),
        ("{}", {}, 2, 1, False),
        ("{}", {}, 1, 2, False),
        ("{}", {"type": "custom"}, 1, 1, False),
        ("{}", {"type": None}, 1, 1, False),
    ],
)
def test_ready_call(arguments, fields, calls, choices, passed, caplog):
    function = {"name": "ready"}
    if arguments is not None:
        function["arguments"] = arguments
    message = {"tool_calls": [{"function": function, **fields}] * calls, "content": "private reply"}

    def proxy(request, start, **kwargs):
        start("200 OK", [])
        return [json.dumps({"choices": [{"message": message}] * choices}).encode()]

    assert _check_ready(proxy, "scripted", []) is passed
    assert "private reply" not in caplog.text


@pytest.mark.parametrize(
    ("status", "names", "passed"),
    [
        (200, ["ready"], True),
        (503, ["ready"], False),
        (200, [], False),
        (200, ["other"], False),
        (200, ["ready", "ready"], False),
    ],
)
def test_remote_owner_check(tmp_path, credential, monkeypatch, status, names, passed):
    from services.api import remote
    from services.worker.server import WorkerServer
    from tests.worker.test_rpc import connect

    upstream = Mock()
    response = upstream.return_value.getresponse.return_value
    response.status = status
    response.reason = "answer"
    response.getheaders.return_value = []
    calls = [{"type": "function", "function": {"name": name, "arguments": "{}"}} for name in names]
    message = {"tool_calls": calls, "content": "private reply"}
    response.read1.side_effect = [json.dumps({"choices": [{"message": message}]}).encode(), b""]
    config = Config(tmp_path / "origin", "picture.example.org", tmp_path / "rooms")
    env = RecordingEnvironment(HELPERS, PNG, PLAIN, [])

    def factory(wid, path):
        env.factory(wid, path)
        env.settings = SimpleNamespace(
            model_route=SimpleNamespace(provider_id="ollama", model="primary"), build_id="current"
        )
        env.proxy = ModelProxy(
            "https://model.invalid/v1",
            primary_model="primary",
            fallbacks=("second",),
            record=path.parent / "record",
            build_id="current",
            connection_factory=upstream,
            picture_digests=lambda: LiveEnvironment._picture_digests(env),
        )
        env._unused = False
        env._picture_digests = LiveEnvironment._picture_digests.__get__(env)
        env.owner_model_check = lambda: LiveEnvironment.owner_model_check(env)
        env.owner_ready = lambda: LiveEnvironment.owner_ready(env)
        return env

    with (
        closing(Workshops(config, factory)) as rooms,
        WorkerServer("rpc", rooms, 42, peer_uid=lambda _: 42, bind_and_activate=False) as server,
    ):
        app = ApiApp(remote.RemoteWorkshops("rpc"), Sessions(secrets.token_bytes(32)), ORIGIN)
        with patch.object(remote, "_connect") as unused:
            call(app, "POST", OWNER, 404, auth="Bearer invalid")
            unused.assert_not_called()
        monkeypatch.setattr(remote, "_connect", lambda _: connect(server))
        session = open_owner(app, credential)
        upstream.assert_called_once()
        request = upstream.return_value.request.call_args
        assert request.args == ("POST", "/v1/chat/completions")
        chat = json.loads(request.kwargs["body"])
        assert chat["model"] == "primary"
        assert all(isinstance(m["content"], str) for m in chat["messages"])
        (tool,) = chat["tools"]
        assert tool["function"]["name"] == "ready"
        assert tool["function"]["parameters"]["properties"] == {}
        row = json.loads(env.proxy.record.read_text())
        assert row.items() >= PASS.items()
        assert row["tries"] == [{"model": "primary", "status": status}]
        started, check = events(app, session)
        assert started == ("owner.started", {})
        name, data = check
        assert name == "owner.model_check"
        assert type(data["elapsed_ms"]) is int and data["elapsed_ms"] >= 0
        assert data == {"model": "primary", "passed": passed, "elapsed_ms": data["elapsed_ms"]}
        if passed:
            assert upload(app, session)["asset_id"]
        else:
            for _ in range(2):
                result = upload(app, session, status=409)
                assert result["fix"] == "The model check did not pass."
                assert events(app, session)[-1] == (
                    "owner.photo_refused",
                    {"reason": "model_check"},
                )
            base, auth = session
            call(app, "POST", base + "/picture", auth=auth, body=PNG, CONTENT_TYPE="image/png")
        upstream.assert_called_once()
        assert "private reply" not in repr(events(app, session))


def test_owner_contract():
    from tests.api.test_openapi import contract

    spec = contract()
    assert spec["paths"][OWNER]["post"]["security"] == [{"ownerToken": []}]
    assert set(spec["components"]["schemas"]["OwnerEvent"]["properties"]["name"]["enum"]) == {
        "owner.started",
        "owner.model_check",
        "owner.photo_accepted",
        "owner.photo_refused",
        "owner.telegram",
    }
