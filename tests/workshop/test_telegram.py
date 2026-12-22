"""Use real owner and helper files, with no Telegram or gateway connection."""

import json
import os
import secrets
import subprocess
import sys
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest

from services.broker import gateway, telegram
from services.ledger import Ledger
from services.workshop.live import LiveEnvironment
from services.workshop.service import Workshops
from tests.api import test_chat_session
from tests.api.test_images import PNG
from tests.workshop import test_service

profiles = test_chat_session.profiles
service = test_service.service
env = test_service.env
OWNER = "98765432101234567890"
CHAT = "6543210987654321"
ACCEPTED = {"state": "transport_accepted", "delivery_unconfirmed": True}
UNEXPECTED = {"state": "send_failed", "error": "UnexpectedResult"}


@pytest.fixture
def credentials(tmp_path, monkeypatch):
    token = tmp_path / "bot"
    secret = secrets.token_urlsafe(32)
    token.write_text(secret)
    token.chmod(0o400)
    owner = tmp_path / "id"
    owner.write_text(OWNER)
    owner.chmod(0o600)
    monkeypatch.setenv("SAY_UNCHEESE_TELEGRAM_TOKEN_FILE", str(token))
    monkeypatch.setenv("SAY_UNCHEESE_TELEGRAM_OWNER_FILE", str(owner))
    return token, owner, secret


@pytest.fixture
def server(profiles, credentials, tmp_path, monkeypatch, caplog, capsys):
    config, factory = profiles
    token, owner, secret = credentials
    start = Mock()

    def inherit(*args, pass_fds, **kwargs):
        proc = Mock()
        proc.poll.return_value = None
        held = os.fdopen(os.dup(pass_fds[0]), "wb")
        proc.exit_gateway = held.close
        start.return_value = proc
        return proc

    start.side_effect = inherit
    monkeypatch.setattr(subprocess, "Popen", start)
    monkeypatch.setattr(gateway.Gateway, "_terminate", lambda proc: proc.exit_gateway())
    rooms = Workshops(config, factory, helper_count=2)
    with closing(rooms):
        yield rooms, token, owner, start
        for room in rooms._rooms.values():
            if getattr(room.env, "telegram", None):
                room.env.telegram.close()
            outputs = [repr(rooms.receipt(room.wid)), repr(list(room.log.stream(0, 0)))]
            outputs += [str(capsys.readouterr()), caplog.text]
            outputs += [str(f.read_bytes()) for f in room.path.parent.rglob("*") if f.is_file()]
            assert all(value not in text for text in outputs for value in (secret, OWNER, CHAT))
            for file in tmp_path.rglob("openclaw.json"):
                assert secret not in file.read_text()


def admit(rooms):
    wid = secrets.token_urlsafe(16)
    rooms.create(wid, None, owner=True, takeback_token=secrets.token_urlsafe())
    return rooms._room(wid)


def test_owner_gateway_only(server):
    rooms, token, _, start = server
    room = admit(rooms)
    room.env.boot()
    start.assert_called_once()
    args, kw = start.call_args
    assert args[0][1:] == ["--profile", "owner", "gateway"]
    assert kw["stdout"] == kw["stderr"] == subprocess.DEVNULL
    assert kw["env"]["HOME"] == str(room.env.gateway.state / "home")
    home = Path(kw["env"]["HOME"])
    config = json.loads((home / ".openclaw-owner/openclaw.json").read_text())
    assert config["channels"] == {
        "telegram": dict(
            enabled=True,
            tokenFile=str(token),
            dmPolicy="allowlist",
            allowFrom=[OWNER],
            groupPolicy="disabled",
            configWrites=False,
            linkPreview=False,
        )
    }
    assert config["commands"]["native"] is False
    assert config["commands"]["ownerAllowFrom"] == ["telegram:" + OWNER]
    assert config["bindings"] == [
        dict(agentId="main", match=dict(channel="telegram", accountId="default"))
    ]
    plugin = config["plugins"]["entries"]["say-uncheese"]["config"]
    assert plugin["owner_id"] == OWNER
    # OpenClaw 2026.12.14 drops before_agent_reply from non-bundled plugins without this.
    assert config["plugins"]["entries"]["say-uncheese"]["hooks"] == {
        "allowConversationAccess": True
    }
    for helper in room.env.profiles.values():
        cfg = json.loads((helper.dir / "openclaw.json").read_text())
        assert "channels" not in cfg and OWNER not in str(cfg)
        assert "hooks" not in cfg["plugins"]["entries"]["say-uncheese"]
        assert (
            cfg["plugins"]["entries"]["say-uncheese"]["config"]["session_salt"]
            == plugin["session_salt"]
        )
    first = room.env.profiles["helper-1"].dir
    assert Path(plugin["state_file"]) == first / "withdrawn.json"
    assert Path(plugin["session_file"]) == first / "session.json"


def test_visitor_does_not_start_a_channel(server):
    rooms, _, _, start = server
    rooms.create("visitor", None)
    room = rooms._room("visitor")
    room.env.boot()
    start.assert_not_called()
    assert "telegram" not in rooms.receipt(room.wid)
    for helper in room.env.profiles.values():
        assert "channels" not in json.loads((helper.dir / "openclaw.json").read_text())


@pytest.mark.parametrize("which", ["token", "owner"])
@pytest.mark.parametrize(
    "defect", ["missing", "symlink", "shared", "unreadable", "empty", "hardlink"]
)
def test_invalid_files(server, which, defect):
    rooms, token, owner, start = server
    path = token if which == "token" else owner
    if defect == "missing":
        path.unlink()
    elif defect == "symlink":
        path.symlink_to(path.rename(path.with_suffix(".real")))
    elif defect == "hardlink":
        os.link(path, path.with_suffix(".link"))
    elif defect == "empty":
        path.chmod(0o600)
        path.write_bytes(b"")
    else:
        path.chmod(0 if defect == "unreadable" else 0o640)
    room = admit(rooms)
    fact = rooms.receipt(room.wid)["telegram"]
    assert fact == {"state": "channel_off", "reason": "invalid_" + which}
    assert json.loads(room.path.with_name("telegram.json").read_text()) == fact
    start.assert_not_called()


@pytest.mark.parametrize("bad", ["0" * 21, "+34", "12\n", " 10", "\u0661"])
def test_bad_owner(server, bad):
    rooms, _, owner, start = server
    owner.write_text(bad)
    assert rooms.receipt(admit(rooms).wid)["telegram"]["reason"] == "invalid_owner"
    start.assert_not_called()


def test_lock_across_workshops_and_release(server, tmp_path, profiles):
    rooms, _, _, start = server
    room = admit(rooms)
    other = profiles[1](secrets.token_urlsafe(16), tmp_path / "other.db")
    busy = other.open_chat(secrets.token_urlsafe())
    assert busy.status == {"state": "channel_busy"}
    busy.close()
    start.assert_called_once()
    room.env.telegram.close()
    next_env = profiles[1](secrets.token_urlsafe(16), tmp_path / "next.db")
    with closing(next_env.open_chat(secrets.token_urlsafe())) as new:
        assert new.status is None and start.call_count == 2


def test_child_releases_lock_and_erases_queue(profiles, credentials, tmp_path, monkeypatch):
    popen = subprocess.Popen

    def child(args, **kwargs):
        assert args[-1] == "gateway"
        return popen([sys.executable, "-I", "-c", "import time; time.sleep(60)"], **kwargs)

    monkeypatch.setattr(subprocess, "Popen", child)
    first = profiles[1](secrets.token_urlsafe(16), tmp_path / "first.db")
    second = profiles[1](secrets.token_urlsafe(16), tmp_path / "second.db")
    with closing(first.open_chat(secrets.token_urlsafe())) as channel:
        proc = channel._proc
        assert proc.poll() is None
        directory = first.gateway.state / "home/.openclaw-owner"
        (directory / "queue").write_text(CHAT)
        with closing(telegram.OwnerChannel(second._profile("helper-1"))) as busy:
            assert busy.status == {"state": "channel_busy"}
        channel.close()
        assert proc.returncode is not None
        with closing(second.open_chat(secrets.token_urlsafe())) as following:
            assert following.status is None and following._proc.poll() is None
        assert not directory.exists()


@pytest.mark.parametrize("end", ["takeback", "failure", "start_failure", "retire"])
def test_owner_stops_before_teardown(server, monkeypatch, end):
    rooms, _, _, start = server
    room = admit(rooms)
    env = room.env
    directory = env.gateway.state / "home/.openclaw-owner"
    assert (directory / "openclaw.json").exists()
    proc = start.return_value
    stop = Mock(wraps=proc.exit_gateway)
    monkeypatch.setattr(proc, "exit_gateway", stop)
    close = Mock(wraps=env.telegram.close)
    monkeypatch.setattr(env.telegram, "close", close)
    if end == "retire":
        room.retire()
    else:
        rooms.put_picture(room.wid, PNG, photo_size=(1, 1))
        if end == "start_failure":
            monkeypatch.setattr(room.worker, "start", Mock(side_effect=RuntimeError))
            with pytest.raises(RuntimeError):
                rooms.grant(room.wid)
        else:
            if end == "failure":
                monkeypatch.setattr(env, "boot", Mock(side_effect=RuntimeError))
            else:
                monkeypatch.setattr(room, "prepare", lambda: None)
            rooms.grant(room.wid)
            rooms.wait_for_jobs(room.wid, 5)
        if end == "takeback":
            assert room.state == "ready"
            withdraw = room.withdraw_without_helpers

            def check_before_commit():
                stop.assert_called_once()
                assert not directory.exists()
                return withdraw()

            monkeypatch.setattr(room, "withdraw_without_helpers", check_before_commit)
            assert rooms.take_back(room.wid)["status"] == "no_helpers"
        else:
            assert room.state == "failed"
    stop.assert_called_once()
    assert not directory.exists()
    room.retire()
    monkeypatch.setattr(env.gateway, "stop", lambda: dict(errors=[], settings_deleted=[]))
    LiveEnvironment.teardown(env)
    stop.assert_called_once()
    close.assert_called_once()


def test_session_error_still_stops_owner(server, monkeypatch):
    room = admit(server[0])
    with monkeypatch.context() as patch:
        patch.setattr("services.workshop.service.remove_sessions", Mock(side_effect=OSError))
        assert not room.try_close_chat()
    assert not (room.env.gateway.state / "home/.openclaw-owner").exists()
    assert room.try_close_chat()


def test_owner_close_error_does_not_block_takeback(service, env, monkeypatch, caplog):
    channel = Mock(status=None)
    channel.close.side_effect = RuntimeError(OWNER)
    monkeypatch.setattr(env, "open_chat", lambda _: channel)
    room = admit(service)
    service.put_picture(room.wid, PNG, photo_size=(1, 1))
    service.grant(room.wid)
    test_service.drafts(room.log)
    assert service.take_back(room.wid)["status"] == "complete"
    assert channel.close.called
    assert "RuntimeError" in caplog.text and OWNER not in caplog.text


def envelope(result):
    return dict(
        kind="send",
        channel="telegram",
        action="send",
        handledBy="core",
        payload=result,
        sendResult=result,
        to=OWNER,
        accountId="default",
        dryRun=False,
    )


@pytest.mark.parametrize(
    "payload,code,expected",
    [
        (dict(deliveryStatus="sent"), 0, ACCEPTED),
        (dict(status="delivery_queued", delivered=False), 0, dict(state="transport_queued")),
        (dict(deliveryStatus="suppressed"), 0, dict(state="send_cancelled", reason="withdrawn")),
        (dict(deliveryStatus="sent"), 1, dict(state="send_failed", error="CalledProcessError")),
        (dict(deliveryStatus="partial_failed"), 0, UNEXPECTED),
        (dict(deliveryStatus="sent", dryRun=True), 0, UNEXPECTED),
        (dict(status="ok"), 0, UNEXPECTED),
        (None, 0, dict(state="send_failed", error="TimeoutExpired")),
    ],
)
def test_send_once(server, monkeypatch, payload, code, expected):
    rooms, token, _, start = server
    room = admit(rooms)
    profile = room.env.gateway.state / "home/.openclaw-owner"
    (profile / "ready").write_text("ready")

    def send(args, **kwargs):
        assert kwargs["env"] == start.call_args.kwargs["env"]
        assert 0 < kwargs["timeout"] <= 60
        assert args[1:9] == [
            "--profile",
            "owner",
            "message",
            "send",
            "--channel",
            "telegram",
            "--target",
            OWNER,
        ]
        assert args[9:] == [
            "--media",
            str(profile / "media/outbound/first.png"),
            "--message",
            "Here is your card.",
            "--json",
        ]
        card = profile / "media/outbound/first.png"
        assert card.read_bytes() == PNG
        assert card.stat().st_mode & 0o777 == 0o600
        assert not (profile / "media/first.png").exists()
        if payload is None:
            raise subprocess.TimeoutExpired(args, 1, output=OWNER)
        if payload.get("deliveryStatus") == "suppressed":
            (profile / "cancel.json").write_text('"withdrawn"')
        body = envelope(payload | {"chatId": CHAT})
        return subprocess.CompletedProcess(args, code, json.dumps(body), token.read_text())

    run = Mock(side_effect=send)
    monkeypatch.setattr(subprocess, "run", run)
    channel = room.env.telegram
    assert channel.send(PNG) == expected
    assert channel.send(PNG) == expected
    room.record_chat(channel.status)
    assert rooms.receipt(room.wid)["telegram"] == expected
    assert json.loads(room.path.with_name("telegram.json").read_text()) == expected
    run.assert_called_once()


def test_first_picture_after_commit_only(service, env, monkeypatch):
    seen = []
    make_card = env.make_card

    def distinct_card(job, on_request):
        outcome = make_card(job, on_request)
        return replace(outcome, card_bytes=f"c{job.version}".encode())

    monkeypatch.setattr(env, "make_card", distinct_card)

    def send(data):
        with closing(Ledger(env.path)) as ledger:
            [version] = ledger.sent_versions(test_service.DIGEST)
            seen.append((version, data))
        return ACCEPTED

    channel = Mock(status=None, send=send)
    monkeypatch.setattr(env, "open_chat", lambda _: channel)
    room = admit(service)
    wid = room.wid
    service.put_picture(wid, PNG, photo_size=(1, 1))
    service.grant(wid)
    for request in test_service.drafts(service.events(wid)):
        service.approve(wid, request)
    service.wait_for_jobs(wid, 5)
    [(version, data)] = seen
    service.take_back(wid)
    channel.close.assert_called_once()
    assert service.receipt(wid)["telegram"] == ACCEPTED
    result = env.path.with_name("telegram.json")
    assert result.stat().st_mode & 0o777 == 0o600
    assert json.loads(result.read_text()) == ACCEPTED
    rows = [json.loads(line) for line in room.log.stream(0, 0)]
    first = next(row["data"]["card"] for row in rows if row["name"] == "card.made")
    assert first == f"c{version}"
    assert data == first.encode()
    assert [r["data"] for r in rows if r["name"] == "owner.telegram"] == [ACCEPTED]


def test_takeback_before_release(service, env, monkeypatch):
    channel = Mock(status=None)
    monkeypatch.setattr(env, "open_chat", lambda _: channel)
    room = admit(service)
    service.put_picture(room.wid, PNG, photo_size=(1, 1))
    service.grant(room.wid)
    test_service.drafts(room.log)
    service.take_back(room.wid)
    channel.send.assert_not_called()
    channel.close.assert_called_once()
    assert "telegram" not in service.receipt(room.wid)


def test_pending_send_does_not_hold_room_lock(service, env, monkeypatch):
    pending, closed = Event(), Event()

    def send(data):
        pending.set()
        assert closed.wait(4)
        return dict(state="send_cancelled", reason="superseded")

    monkeypatch.setattr(env, "open_chat", lambda _: Mock(status=None, send=send))
    room = admit(service)
    monkeypatch.setattr(room, "close_chat", closed.set)
    service.put_picture(room.wid, PNG, photo_size=(1, 1))
    service.grant(room.wid)
    for request in test_service.drafts(room.log):
        service.approve(room.wid, request)
    assert pending.wait(2)
    service.take_back(room.wid)
    assert service.receipt(room.wid)["telegram"]["state"] == "send_cancelled"


def test_owner_delivery_docs_and_server_check():
    doc = Path("docs/API.md").read_text()
    section = " ".join(doc.split("### Owner Telegram")[1].split("## Workshop steps")[0].split())
    assert "send hook approves" in section and "receipt shows the card as sent" in section
    assert "stops the owner gateway at once" in section and "drops any send" in section
    for term in [
        "telegram-bot-token",
        "telegram-owner-id",
        "transport_accepted",
        "delivery_unconfirmed",
        "transport_queued",
        "send_cancelled",
        "send_failed",
        "channel_off",
        "channel_busy",
        "cannot remove a card from Telegram",
    ]:
        assert term in doc
    script = Path("deploy/run_owner_delivery.sh").read_text()
    assert "owner-token" in script and "test_owner_delivery.py" in script


@pytest.mark.parametrize("early", [False, True])
def test_hand_check_verifies_the_release_and_transport_together(early):
    from tests.live.test_owner_delivery import check_result

    sent = [{"name": "card.released"}, {"name": "owner.telegram", "data": ACCEPTED}]
    check_result([], {}, early=True)
    check_result(sent, {"telegram": ACCEPTED}, early=False)
    with pytest.raises(AssertionError):
        check_result(sent * 2, {"telegram": ACCEPTED}, early=early)
    with pytest.raises(AssertionError):
        check_result([], {"telegram": {"state": "channel_off"}}, early=early)


SENT = {"deliveryStatus": "sent"}


@pytest.mark.parametrize(
    "body",
    [
        {"payload": SENT},
        envelope(SENT) | {"kind": "poll"},
        envelope(SENT) | {"sendResult": {"deliveryStatus": "failed"}},
        envelope(SENT) | {"sendResult": SENT | {"error": OWNER}},
        envelope(SENT) | {"sendResult": []},
        envelope(SENT) | {"handledBy": "plugin"},
        envelope(SENT) | {"dryRun": 0},
        envelope(SENT) | {"partialDelivery": True},
        envelope(SENT) | {"sendResult": SENT | {"partialDelivery": {}}},
        envelope(SENT) | {"payload": SENT | {"results": [{"partialDelivery": True}]}},
        envelope(SENT) | {"delivered": False},
        envelope(SENT) | {"sendResult": SENT | {"delivered": False}},
        envelope(SENT) | {"payload": {"deliveryStatus": "failed"}},
        envelope(SENT) | {"payload": None},
        envelope(SENT) | {"payload": SENT | {"status": "delivery_queued"}},
        envelope(SENT) | {"payload": SENT | {"status": "failed"}},
        envelope(SENT) | {"payload": SENT | {"error": OWNER}},
        envelope(SENT) | {"payload": {"status": "delivery_queued", "delivered": False}},
        envelope({"status": "delivery_queued"}),
        None,
        # The core path refuses nested failure markers too (Gemini review of #153).
        envelope(SENT) | {"deliveryStatus": "failed"},
        envelope(SENT) | {"sendResult": SENT | {"receipt": {"ok": False}}},
        envelope(SENT) | {"sendResult": SENT | {"receipt": {"error": "send failed"}}},
        envelope(SENT) | {"sendResult": SENT | {"receipt": {"dryRun": True}}},
        envelope(SENT) | {"payload": SENT | {"receipt": {"deliveryStatus": "failed"}}},
        envelope(SENT) | {"payload": SENT | {"receipt": {"status": "suppressed"}}},
        envelope(SENT) | {"sendResult": SENT | {"hookEffect": {"cancelReason": "withdrawn"}}},
        envelope(SENT) | {"sendResult": SENT | {"cancelReason": "withdrawn"}},
    ],
)
def test_unexpected_transport_result(tmp_path, body):
    result = subprocess.CompletedProcess([], 0, json.dumps(body))
    assert telegram._result(result, tmp_path, OWNER) == UNEXPECTED


@pytest.mark.parametrize("field", ["kind", "action", "channel", "handledBy", "sendResult"])
def test_missing_send_field(tmp_path, field):
    body = envelope(SENT)
    del body[field]
    result = subprocess.CompletedProcess([], 0, json.dumps(body))
    assert telegram._result(result, tmp_path, OWNER) == UNEXPECTED


def test_send_without_optional_fields(tmp_path):
    body = envelope(SENT)
    del body["payload"], body["dryRun"]
    result = subprocess.CompletedProcess([], 0, json.dumps(body))
    assert telegram._result(result, tmp_path, OWNER) == ACCEPTED


# `openclaw message send --json` through the owner gateway, measured on OpenClaw
# 2026.12.14 (su-worker, 2026-12-22). The chat id is the owner's.
PLUGIN_SENT = dict(
    action="send",
    channel="telegram",
    dryRun=False,
    handledBy="plugin",
    messageId="3",
    payload=dict(ok=True, messageId="3", chatId=OWNER, receipt={}),
)
PLUGIN_SUPPRESSED = dict(
    action="send",
    channel="telegram",
    dryRun=False,
    handledBy="plugin",
    payload=dict(status="suppressed", reason="cancelled_by_message_sending_hook"),
)


def test_send_records_measured_plugin_output(server, monkeypatch):
    rooms, token, _, _ = server
    room = admit(rooms)
    profile = room.env.gateway.state / "home/.openclaw-owner"
    (profile / "ready").write_text("ready")

    def send(args, **kwargs):
        assert args[args.index("--media") + 1] == str(profile / "media/outbound/first.png")
        return subprocess.CompletedProcess(args, 0, json.dumps(PLUGIN_SENT), token.read_text())

    monkeypatch.setattr(subprocess, "run", Mock(side_effect=send))
    assert room.env.telegram.send(PNG) == ACCEPTED


def test_measured_plugin_send(tmp_path):
    result = subprocess.CompletedProcess([], 0, json.dumps(PLUGIN_SENT))
    assert telegram._result(result, tmp_path, OWNER) == ACCEPTED


def test_measured_plugin_suppression_without_private_reason(tmp_path):
    result = subprocess.CompletedProcess([], 0, json.dumps(PLUGIN_SUPPRESSED))
    assert telegram._result(result, tmp_path, OWNER) == dict(
        state="send_cancelled", reason="unavailable"
    )


def test_measured_plugin_suppression_prefers_private_reason(tmp_path):
    (tmp_path / "cancel.json").write_text('"withdrawn"')
    result = subprocess.CompletedProcess([], 0, json.dumps(PLUGIN_SUPPRESSED))
    assert telegram._result(result, tmp_path, OWNER) == dict(
        state="send_cancelled", reason="withdrawn"
    )


@pytest.mark.parametrize(
    "body",
    [
        PLUGIN_SENT | {"payload": PLUGIN_SENT["payload"] | {"chatId": CHAT}},
        PLUGIN_SENT
        | {"payload": {k: v for k, v in PLUGIN_SENT["payload"].items() if k != "chatId"}},
        PLUGIN_SENT | {"payload": PLUGIN_SENT["payload"] | {"ok": False}},
        PLUGIN_SENT | {"payload": {k: v for k, v in PLUGIN_SENT["payload"].items() if k != "ok"}},
        PLUGIN_SENT | {"payload": PLUGIN_SENT["payload"] | {"messageId": "4"}},
        PLUGIN_SENT | {"payload": PLUGIN_SENT["payload"] | {"messageId": ""}},
        PLUGIN_SENT | {"messageId": "x3", "payload": PLUGIN_SENT["payload"] | {"messageId": "x3"}},
        PLUGIN_SENT | {"payload": PLUGIN_SENT["payload"] | {"error": "Forbidden"}},
        PLUGIN_SENT | {"payload": PLUGIN_SENT["payload"] | {"status": "failed"}},
        PLUGIN_SENT | {"payload": PLUGIN_SENT["payload"] | {"delivered": False}},
        PLUGIN_SENT | {"payload": PLUGIN_SENT["payload"] | {"partialDelivery": True}},
        PLUGIN_SENT | {"dryRun": True},
        {k: v for k, v in PLUGIN_SENT.items() if k != "dryRun"},
        PLUGIN_SENT | {"channel": "discord"},
        PLUGIN_SENT | {"action": "poll"},
        PLUGIN_SENT | {"kind": "poll"},
        PLUGIN_SENT | {"handledBy": "core"},
        {k: v for k, v in PLUGIN_SENT.items() if k != "messageId"},
        PLUGIN_SENT | {"payload": None},
        PLUGIN_SUPPRESSED | {"channel": "discord"},
        PLUGIN_SUPPRESSED | {"dryRun": True},
        # A success body never carries a contradictory status anywhere inside it.
        PLUGIN_SENT | {"sendResult": {"deliveryStatus": "failed"}},
        PLUGIN_SENT | {"sendResult": {"deliveryStatus": "suppressed"}},
        PLUGIN_SENT | {"sendResult": {"deliveryStatus": "sent"}},
        PLUGIN_SENT | {"payload": PLUGIN_SENT["payload"] | {"deliveryStatus": "partial_failed"}},
        PLUGIN_SENT | {"payload": PLUGIN_SENT["payload"] | {"receipt": {"ok": False}}},
        PLUGIN_SENT | {"payload": PLUGIN_SENT["payload"] | {"receipt": {"error": "Forbidden"}}},
        PLUGIN_SENT | {"payload": PLUGIN_SENT["payload"] | {"receipt": {"dryRun": True}}},
        PLUGIN_SENT | {"payload": PLUGIN_SENT["payload"] | {"receipt": {"status": "failed"}}},
        PLUGIN_SENT | {"payload": PLUGIN_SENT["payload"] | {"receipt": [{"ok": False}]}},
        # Codex round 3: a nested core result, or any cancel marker, is never a plugin send.
        PLUGIN_SENT
        | {"payload": PLUGIN_SENT["payload"] | {"sendResult": {"deliveryStatus": "sent"}}},
        PLUGIN_SENT | {"payload": PLUGIN_SENT["payload"] | {"cancelReason": "withdrawn"}},
        PLUGIN_SENT | {"payload": PLUGIN_SENT["payload"] | {"hookEffect": {}}},
    ],
)
def test_unexpected_plugin_result(tmp_path, body):
    result = subprocess.CompletedProcess([], 0, json.dumps(body))
    assert telegram._result(result, tmp_path, OWNER) == UNEXPECTED


def test_malformed_send_output(tmp_path):
    result = subprocess.CompletedProcess([], 0, b"not json")
    assert telegram._result(result, tmp_path, OWNER) == UNEXPECTED


@pytest.mark.parametrize("running", [False, True])
def test_failed_gateway_is_not_allowed_to_send_direct(server, monkeypatch, running):
    rooms, _, _, start = server
    room = admit(rooms)
    profile = room.env.gateway.state / "home/.openclaw-owner"
    if not running:
        start.return_value.poll.return_value = 1
        (profile / "ready").write_text("ready")
    else:
        assert start.return_value.poll() is None
        assert not (profile / "ready").exists()
    command = Mock()
    monkeypatch.setattr(subprocess, "run", command)
    assert room.env.telegram.send(PNG) == {"state": "send_failed", "error": "GatewayUnavailable"}
    command.assert_not_called()
    assert not (profile / "media/outbound/first.png").exists()


def test_lock_follows_gateway_exit_even_before_room_cleanup(server, profiles, tmp_path):
    rooms, _, _, start = server
    room = admit(rooms)
    start.return_value.exit_gateway()
    second = profiles[1](secrets.token_urlsafe(16), tmp_path / "after-crash.db")
    with closing(second.open_chat(secrets.token_urlsafe())) as channel:
        assert channel.status is None
    room.env.telegram.close()


def test_wrong_file_owner_and_aliased_token(server, monkeypatch):
    rooms, token, _, start = server
    monkeypatch.setenv("SAY_UNCHEESE_TELEGRAM_OWNER_FILE", str(token))
    room = admit(rooms)
    assert rooms.receipt(room.wid)["telegram"]["reason"] == "invalid_owner"
    start.assert_not_called()


def test_foreign_uid_is_rejected(server, monkeypatch):
    rooms, _, _, start = server
    uid = os.geteuid()
    monkeypatch.setattr(os, "geteuid", lambda: uid + 1)
    room = admit(rooms)
    assert rooms.receipt(room.wid)["telegram"]["reason"] == "invalid_token"
    start.assert_not_called()


def test_gateway_suppression_never_publishes_an_untrusted_reason(server, monkeypatch):
    rooms, _, _, _ = server
    room = admit(rooms)
    profile = room.env.gateway.state / "home/.openclaw-owner"
    (profile / "ready").write_text("ready")
    payload = {"deliveryStatus": "suppressed", "hookEffect": {"cancelReason": OWNER}}
    result = subprocess.CompletedProcess([], 0, json.dumps(envelope(payload)))
    monkeypatch.setattr(subprocess, "run", Mock(return_value=result))
    fact = room.env.telegram.send(PNG)
    assert fact == {"state": "send_cancelled", "reason": "unavailable"}
    room.record_chat(fact)


def test_manual_check_accepts_early_hook_cancellation(monkeypatch):
    from tests.live import test_owner_delivery as manual

    sent = []
    fact = {"state": "send_cancelled", "reason": "superseded"}

    def request(path, token, body=None, media=None, *, create=False):
        sent.append(path)
        if path.endswith("/takeback"):
            assert body == b"{}"
            return {"status": "complete"}
        if create:
            return {"workshop_id": "a" * 16, "token": "test"}
        if "/events?" in path:
            return [
                {"name": "access.requested", "data": {"request": "first"}, "seq": 1},
                {"name": "owner.telegram", "data": fact, "seq": 2},
            ]
        if path.endswith("/receipt"):
            return {"telegram": fact}

    monkeypatch.setattr(manual, "_request", request)
    manual._workshop("test", PNG, "image/png", early=True)
    first = next(i for i, path in enumerate(sent) if "/events?" in path)
    assert sent[first + 1].endswith("/takeback")
    assert not any(path.endswith("/approve") for path in sent)
    assert sum(path.endswith("/takeback") for path in sent) == 1


def test_telegram_files_sit_where_the_gateway_user_can_open_them():
    # /etc/say-uncheese/credentials is root-only (0700): the gateway user cannot traverse it.
    services = Path("deploy/provision.sh").read_text().split("# Workshop services", 1)[1]
    assert 'install -d -o root -g root -m 0700 "$credentials"' in services
    assert 'install -d -o "$GW_USER" -g "$GW_USER" -m 0700 "$config/telegram"' in services
    assert telegram._CREDENTIALS == Path("/etc/say-uncheese/telegram")
