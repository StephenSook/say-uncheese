"""Exercise the worker and API together without starting a gateway."""

import json
import os
import socket
import struct
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event
from unittest.mock import Mock

import pytest

from services.api.events import EventLog
from services.api.images import MAX_BYTES
from services.api.service import (
    Busy,
    OwnerWorkshops,
    PhotoRefused,
    PhotoTooLarge,
    UnknownCard,
    UnknownRequest,
    WrongState,
)
from services.ledger import Ledger
from services.renderer_py.verify import MAX_FILE
from tests.workshop import test_service

env = test_service.env
service = test_service.service


def connect(server):
    client, peer = socket.socketpair()
    client.settimeout(2)
    if server.verify_request(peer, ""):
        server.process_request(peer, "")
    else:
        server.shutdown_request(peer)
    return client


@pytest.fixture
def rpc(monkeypatch):
    from services.api import remote
    from services.worker.server import WorkerServer

    service = Mock(spec=OwnerWorkshops)
    service.create.return_value = None
    service.status.return_value = {"open": 1}
    with WorkerServer("rpc", service, 42, peer_uid=lambda _: 42, bind_and_activate=False) as server:
        monkeypatch.setattr(remote, "_connect", lambda _: connect(server))
        yield remote.RemoteWorkshops("rpc"), service, server


def test_every_api_request_can_hold_its_room_and_do_its_work(rpc):
    from services.api.app import _ThreadedServer

    with _ThreadedServer(("127.0.0.1", 0), None, bind_and_activate=False) as api:
        assert rpc[2].slots._value >= 2 * api._slots._value > 0


def test_round_trip(rpc):
    remote, service, _ = rpc
    remote.create("room", " sender ", remaining=lambda: 60)
    remaining = service.create.call_args.kwargs["remaining"]
    assert 0 < remaining() <= 60
    service.create.assert_called_once_with("room", " sender ", remaining=remaining)
    service.put_picture.return_value = "asset"
    png = b"\x89PNG\r\n\x00\xff"
    assert remote.put_picture("room", png) == "asset"
    service.put_picture.assert_called_once_with("room", png)
    for op, args in [
        ("grant", ("room",)),
        ("approve", ("room", "draft")),
        ("take_back", ("room",)),
        ("receipt", ("room",)),
        ("status", ()),
        ("numbers", ()),
    ]:
        method = getattr(service, op)
        method.return_value = {"result": op}
        assert getattr(remote, op)(*args) == {"result": op}
        method.assert_called_once_with(*args)
    service.card.return_value = png
    assert remote.card("room", "c1") == png
    service.card.assert_called_once_with("room", "c1")
    service.card.return_value = None
    assert remote.card("room", "c2") is None
    log = EventLog()
    for number in range(3):
        log.append("card.made", {"n": number})
    service.events.return_value = log
    assert list(remote.events("room").stream(1, 0, clock=lambda: 0)) == list(log.stream(1, 0))
    assert list(remote.events("room").stream(3, 0)) == []
    service.events.assert_called_with("room")


@pytest.mark.parametrize("error", [WrongState, UnknownCard, UnknownRequest, Busy, ValueError])
def test_public_errors(rpc, error):
    remote, service, _ = rpc
    service.status.side_effect = error("private detail")
    with pytest.raises(error) as caught:
        remote.status()
    assert "private detail" not in str(caught.value)


def raw(server, request):
    with connect(server) as sock:
        sock.sendall(request)
        if request.endswith(b"short"):
            sock.shutdown(socket.SHUT_WR)
        with sock.makefile("rb") as stream:
            return stream.read()


def test_create_keeps_takeback_token_out_of_errors(rpc, capsys):
    remote, service, _ = rpc
    token = os.urandom(32).hex()
    service.create.side_effect = RuntimeError(token)
    with pytest.raises(RuntimeError, match="Internal"):
        remote.create("a" * 22, None, owner=True, takeback_token=token)
    log = capsys.readouterr()
    assert "create RuntimeError" in log.err
    if token in log.err + log.out:
        pytest.fail("Takeback token in worker log.")
    service.create.reset_mock()
    with pytest.raises(ValueError):
        remote.create("a" * 22, None, takeback_token=token)
    service.create.assert_not_called()


def test_owner_round_trip(rpc):
    remote, service, _ = rpc
    assert isinstance(remote, OwnerWorkshops)
    wid = "a" * 22
    token = os.urandom(32).hex()
    remote.create(wid, None, owner=True, takeback_token=token)
    service.create.assert_called_once_with(
        wid, None, remaining=None, owner=True, takeback_token=token
    )
    for owner in (True, False):
        service.is_owner.return_value = owner
        assert remote.is_owner("room") is owner
        service.is_owner.assert_called_with("room")
    service.put_picture.return_value = "asset"
    assert remote.put_picture("room", b"png", photo_size=(12, 6)) == "asset"
    service.put_picture.assert_called_once_with("room", b"png", photo_size=(12, 6))
    service.put_picture.side_effect = PhotoTooLarge("private detail")
    with pytest.raises(PhotoTooLarge) as caught:
        remote.put_picture("room", b"png", photo_size=(12, 6))
    assert "private" not in str(caught.value)


@pytest.mark.parametrize(
    "reason",
    [
        "route",
        "record_shared",
        "record_failed",
        "record_missing",
        "no_chat",
        "model_check",
    ],
)
def test_photo_reason_only(rpc, reason):
    from services.worker.protocol import encode, frame

    remote, service, server = rpc
    refused = PhotoRefused(reason)
    service.put_picture.side_effect = refused
    request = encode({"op": "put_photo", "args": {"workshop_id": "room", "width": 1, "height": 1}})
    assert json.loads(raw(server, request + frame(b"x"))) == {
        "error": {"type": "PhotoRefused", "reason": reason}
    }
    with pytest.raises(PhotoRefused) as caught:
        remote.put_picture("room", b"x", photo_size=(1, 1))
    assert caught.value.reason == reason
    assert str(caught.value) == str(refused) != reason


def test_unknown_photo_reason_stays_private(rpc):
    from services.api.remote import decode_reply

    with pytest.raises(ValueError):
        PhotoRefused("private text")
    with pytest.raises(ValueError):
        decode_reply(b'{"error":{"type":"PhotoRefused","reason":"private text"}}')


@pytest.mark.parametrize(
    ("op", "args"),
    [
        ("create", dict(sender_name=None, expires_in=None, owner=True, extra=1)),
        ("create", dict(sender_name=None, expires_in=None, owner=True)),
        ("create", dict(sender_name=None, expires_in=None, takeback_token="visitor")),
        ("create", dict(sender_name=None, expires_in=None, owner=1)),
        ("create", dict(sender_name=None, expires_in=None, owner=None)),
        ("is_owner", dict(extra=True)),
        ("is_owner", dict(workshop_id=1)),
        ("put_picture", dict(width=2, height=1)),
        ("put_photo", dict(width=1, height=1, extra=False)),
        ("put_photo", dict(width=1)),
        ("put_photo", dict(width=True, height=1)),
        ("put_photo", dict(width=1, height="1")),
        ("put_photo", dict(width=1, height=0)),
    ],
)
def test_owner_argument_validation(rpc, op, args):
    from services.worker.protocol import encode

    _, service, server = rpc
    request = encode({"op": op, "args": {"workshop_id": "room"} | args})
    assert json.loads(raw(server, request))["error"]["type"] == "ValueError"
    assert not service.mock_calls


def test_internal_error(rpc, capsys):
    remote, service, server = rpc
    service.status.side_effect = RuntimeError("private detail")
    assert json.loads(raw(server, b'{"op":"status","args":{}}\n')) == {
        "error": {"type": "Internal"}
    }
    with pytest.raises(RuntimeError, match="Internal"):
        remote.status()
    err = capsys.readouterr().err
    assert "private detail" not in err
    assert err.splitlines() == ["status RuntimeError"] * 2


def test_log_omits_untrusted_fields(rpc, capsys):
    remote, service, server = rpc
    service.card.side_effect = UnknownCard("private marker")
    with pytest.raises(UnknownCard):
        remote.card("private room", "private id")
    raw(server, b'{"op":"private marker","args":{}}\n')
    assert capsys.readouterr().err.splitlines() == ["card UnknownCard", "request ValueError"]


def test_connection_error_log(rpc, capsys):
    _, _, server = rpc
    try:
        raise OSError("private marker")
    except OSError:
        server.handle_error(None, "private path")
    assert capsys.readouterr().err == "connection OSError\n"


@pytest.mark.parametrize("size", [3 * 1024 * 1024, MAX_FILE])
def test_large_card(rpc, size):
    remote, service, _ = rpc
    card = bytes(range(256)) * (size // 256)
    assert len(card) == size
    service.card.return_value = card
    assert remote.card("room", "id") == card


def test_only_released_cards_cross_socket(rpc, service, env):
    remote, _, server = rpc
    server.service = service
    test_service.start(service, "room")
    for request in test_service.drafts(service.events("room")):
        service.approve("room", request)
    service.wait_for_jobs("room", 3)
    with closing(Ledger(env.path)) as ledger:
        [released] = ledger.sent_versions(test_service.DIGEST)
        pending = ledger.pending()
    assert remote.card("room", f"c{released}") == env.picture
    assert pending
    with pytest.raises(UnknownCard):
        remote.card("room", f"c{pending[0].version}")


def test_worker_refuses_oversized_card(rpc):
    remote, service, _ = rpc
    service.card.return_value = bytes(MAX_FILE + 1)
    with pytest.raises(ValueError, match="Workshop request failed"):
        remote.card("room", "id")


def test_api_refuses_oversized_card_header(monkeypatch):
    from services.api import remote

    client, peer = socket.socketpair()
    with client, peer:
        monkeypatch.setattr(remote, "_connect", lambda _: client)
        peer.sendall(b'{"ok":true}\n' + struct.pack("!I", MAX_FILE + 1))
        peer.shutdown(socket.SHUT_WR)
        with pytest.raises(ValueError, match="Frame too long"):
            remote.RemoteWorkshops("rpc").card("room", "id")


def test_api_refuses_oversized_upload(rpc):
    remote, service, _ = rpc
    with pytest.raises(ValueError, match="Frame too long"):
        remote.put_picture("room", bytes(MAX_BYTES + 1))
    service.put_picture.assert_not_called()


def test_frames(rpc):
    _, service, server = rpc
    service.card.return_value = b"\xff\n"
    reply = raw(server, b'{"op":"card","args":{"workshop_id":"room","card_id":"id"}}\n')
    line, data = reply.split(b"\n", 1)
    assert json.loads(line) == {"ok": True}
    assert data == struct.pack("!I", 2) + b"\xff\n"
    service.put_picture.return_value = "asset"
    reply = raw(server, UPLOAD + struct.pack("!I", 2) + b"\xff\n")
    assert json.loads(reply) == {"ok": "asset"}
    service.put_picture.assert_called_once_with("room", b"\xff\n")


UPLOAD = b'{"op":"put_picture","args":{"workshop_id":"room"}}\n'


@pytest.mark.parametrize(
    "request_bytes",
    [
        b'{"op":"status","args":{}}' + b" " * 65536 + b"\n",
        UPLOAD + struct.pack("!I", MAX_BYTES + 1),
        UPLOAD + struct.pack("!I", 8) + b"short",
        b'{"op":"close","args":{}}\n',
        b'{"op":"close","op":"status","args":{}}\n',
        b'{"op":"status","args":{"workshop_id":null}}\n',
        b'{"op":"status","args":{"unexpected":true}}\n',
        b'{"op":"create","args":{"workshop_id":"room","sender_name":null,"expires_in":NaN}}\n',
    ],
    ids=["line", "frame", "short", "op", "duplicate", "null", "args", "expiry"],
)
def test_refuse_invalid_input(rpc, request_bytes):
    _, service, server = rpc
    assert json.loads(raw(server, request_bytes))["error"]["type"] == "ValueError"
    assert not service.mock_calls


@pytest.mark.parametrize("line", [b'{"op":\n', b'{"op":"\xff","args":{}}\n'], ids=["json", "utf8"])
def test_request_decode_error(rpc, line):
    _, service, server = rpc
    assert json.loads(raw(server, line))["error"]["type"] == "ValueError"
    assert not service.mock_calls


def test_status_during_events_poll(rpc):
    remote, service, _ = rpc
    waiting, release = Event(), Event()

    def stream(after, wait):
        waiting.set()
        assert release.wait(wait)
        yield b'{"seq":1}\n'

    service.events.return_value.stream.side_effect = stream
    with ThreadPoolExecutor(max_workers=1) as pool:
        poll = pool.submit(remote.events("room").stream, 0, 5)
        try:
            assert waiting.wait(1)
            assert remote.status() == {"open": 1}
            assert not poll.done()
        finally:
            release.set()
        assert list(poll.result(timeout=2)) == [b'{"seq":1}\n']


def test_refuse_bad_peer(rpc):
    remote, service, server = rpc
    server.peer_uid = lambda _: 41
    with pytest.raises(Busy):
        remote.status()
    assert not service.mock_calls


def test_peer_lookup_failure(rpc, capsys):
    _, _, server = rpc
    server.peer_uid = Mock(side_effect=OSError)
    client, peer = socket.socketpair()
    with client, peer:
        assert server.verify_request(peer, "") is False
        server.peer_uid.assert_called_once_with(peer)
    assert capsys.readouterr().err == "peer_uid OSError\n"


def test_linux_uid():
    from services.worker.server import linux_uid

    if sys.platform != "linux":
        if os.environ.get("CI"):
            pytest.fail("The worker peer credential check requires Linux in CI.")
        pytest.skip("SO_PEERCRED requires Linux.")
    client, peer = socket.socketpair()
    with client, peer:
        assert linux_uid(peer) == os.getuid()


def test_read_timeout(rpc):
    _, service, server = rpc
    server.read_timeout = 0.05
    with connect(server) as sock:
        sock.sendall(b"{")
        assert json.loads(sock.recv(4096))["error"]["type"] == "Internal"
    assert not service.mock_calls


def test_dead_socket():
    from services.api.remote import RemoteWorkshops

    remote = RemoteWorkshops("/dev/null/absent")
    with pytest.raises(Busy):
        remote.numbers()
    with pytest.raises(Busy):
        remote.events("room").stream(0, 0)


def test_error_before_stream_headers(rpc):
    remote, service, _ = rpc
    service.events.side_effect = WrongState
    with pytest.raises(WrongState):
        remote.events("room").stream(0, 0)


def test_unknown_error():
    from services.api.remote import decode_reply

    with pytest.raises(ValueError):
        decode_reply(b'{"error":{"type":"Other","message":"private detail"}}\n')


@pytest.mark.parametrize(("op", "timeout"), [("take_back", 900), ("grant", 120), ("status", 120)])
def test_worker_reply_timeout(monkeypatch, op, timeout):
    from unittest.mock import MagicMock

    from services.api import remote

    sock = MagicMock()
    sock.__enter__.return_value = sock
    monkeypatch.setattr(socket, "socket", lambda _: sock)
    with remote._exchange("rpc", op, {}):
        sock.settimeout.assert_called_with(timeout)
