import json
import os
import stat
import sys
import tomllib
from pathlib import Path
from unittest.mock import Mock

import pytest

from services.guard import guard
from services.guard import ledger_adapter as ledger

from .conftest import MemoryChannel
from .test_guard import BLOCK, evaluate, network, update


@pytest.fixture
def server(monkeypatch):
    fake = Mock()
    monkeypatch.setattr(guard, "make_server", Mock(return_value=fake))
    monkeypatch.delenv("WITHDRAWAL_GUARD_TOKEN", raising=False)
    previous = os.umask(0o077)
    try:
        yield fake
    finally:
        os.umask(previous)


def run(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["guard", *map(str, args)])
    guard.main()


def test_cli_guard_joins_each_decision_to_its_annotation(monkeypatch, state):
    channel = MemoryChannel()
    channel.start = Mock()
    channel.wait_for_termination = Mock()
    monkeypatch.setattr(guard.grpc, "server", Mock(return_value=channel))
    monkeypatch.setattr(guard, "bind_listener", Mock())
    monkeypatch.setattr(os, "umask", Mock())
    run(monkeypatch, "--ledger", state)
    client = guard.rpc.GatewayInterceptorStub(channel)
    rule_id = ledger.change(state, "withdraw", "take back", rule=BLOCK)["id"]
    request = update(network())
    denied = evaluate(client, request)
    assert not denied.allowed
    ledger.change(state, "restore", "restore grant", rule_id=rule_id)
    allowed = evaluate(client, request)
    assert allowed.allowed
    log = state.with_name("decisions.jsonl").read_text()
    first, second = map(json.loads, log.splitlines())
    assert first["matched_rule_id"] == rule_id
    for row, reply, decision in ((first, denied, "deny"), (second, allowed, "allow")):
        assert row["decision_id"] and row["decision_id"] == reply.log_annotations["decision_id"]
        assert row["binding_id"] == "validate-UpdateConfig"
        assert row["decision"] == reply.log_annotations["decision"] == decision
    assert first["decision_id"] != second["decision_id"]


def test_default_listener_matches_manifest(monkeypatch, server):
    config = tomllib.loads(Path(guard.__file__).with_name("manifest.toml").read_text())
    (entry,) = config["openshell"]["gateway"]["interceptors"]
    assert entry["grpc_endpoint"] == "unix:///run/say-uncheese/guard.sock"
    assert guard.DEFAULT_LISTEN == entry["grpc_endpoint"]
    bind = Mock()
    monkeypatch.setattr(guard, "bind_listener", bind)
    run(monkeypatch)
    bind.assert_called_once_with(server, guard.DEFAULT_LISTEN)
    server.start.assert_called_once()


def test_private_listener_before_serving(monkeypatch, server, tmp_path):
    sock = tmp_path / "private" / "guard.sock"
    address = f"unix://{sock}"
    original = Path.lstat

    def fake_socket(path):
        info = original(path)
        if path == sock:
            return os.stat_result((stat.S_IFSOCK | stat.S_IMODE(info.st_mode), *info[1:]))
        return info

    def bind(value):
        assert value == address
        assert stat.S_IMODE(sock.parent.stat().st_mode) == 0o700
        sock.touch(mode=0o700)
        return 1

    def start():
        assert stat.S_IMODE(sock.stat().st_mode) == 0o600

    monkeypatch.setattr(Path, "lstat", fake_socket)
    server.add_insecure_port.side_effect = bind
    server.start.side_effect = start
    run(monkeypatch, "--listen", address)
    server.start.assert_called_once()


@pytest.mark.parametrize("unsafe", ["shared", "symlink"])
def test_untrusted_listener_directory(monkeypatch, server, tmp_path, unsafe):
    directory = tmp_path / "private"
    if unsafe == "shared":
        directory.mkdir()
        directory.chmod(0o755)
    else:
        directory.symlink_to(tmp_path)
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, "--listen", f"unix://{directory}/guard.sock")
    assert exc.value.code == 2
    server.add_insecure_port.assert_not_called()
    server.start.assert_not_called()


def test_loopback_only_with_explicit_flag(monkeypatch, server):
    address = "127.0.0.1:5050"
    with pytest.raises(SystemExit):
        run(monkeypatch, "--listen", address)
    with pytest.raises(SystemExit):
        run(monkeypatch, "--listen", "0.0.0.0:5050", "--allow-loopback-tcp")
    server.add_insecure_port.assert_not_called()
    run(monkeypatch, "--listen", address, "--allow-loopback-tcp")
    server.add_insecure_port.assert_called_once_with(address)


def test_gateway_requires_ca(monkeypatch, server, capsys):
    channel = Mock()
    monkeypatch.setattr(guard, "reader_channel", channel)
    with pytest.raises(SystemExit):
        run(monkeypatch, "--listen", "unix:///run/example/guard.sock", "--gateway", "local:443")
    assert "--gateway-ca" in capsys.readouterr().err
    channel.assert_not_called()
    server.start.assert_not_called()


@pytest.mark.parametrize("mode", [0o640, 0o604])
def test_readable_client_key_rejected_before_tls(monkeypatch, server, tmp_path, mode):
    path = tmp_path / "empty"
    path.touch()
    path.chmod(mode)
    tls = Mock()
    monkeypatch.setattr(guard.grpc, "ssl_channel_credentials", tls)
    monkeypatch.setattr(guard.grpc, "secure_channel", Mock())
    with pytest.raises(ValueError, match="0600"):
        guard.reader_channel("localhost:443", path, path, path)
    tls.assert_not_called()
