"""Gateway lifecycle and evidence checks without a running gateway or Docker."""

import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path
from unittest.mock import DEFAULT, Mock, call

import pytest

from services.broker.gateway import GATEWAY_SETTINGS, Gateway, GatewayError
from services.guard import ledger_adapter
from tests.broker.test_gateway_boot import assert_settings_removed


def result(code=0, stdout="", stderr=""):
    return subprocess.CompletedProcess([], code, stdout, stderr)


@pytest.fixture
def gateway(tmp_path, monkeypatch):
    gw = Gateway(prefix=tmp_path, evidence=tmp_path / "evidence")
    gw.cli.parent.mkdir()
    gw.cli.touch()
    gw.gw_bin.touch()
    dirs = Mock()
    dirs.mkdtemp.side_effect = lambda **kwargs: tempfile.mkdtemp(dir=tmp_path)
    monkeypatch.setattr("services.broker.gateway.tempfile", dirs)
    monkeypatch.setattr(subprocess, "run", Mock(return_value=result()))
    proc = Mock(pid=123, returncode=None)
    proc.poll.side_effect = lambda: proc.returncode
    proc.wait.side_effect = lambda timeout: setattr(proc, "returncode", -signal.SIGTERM)
    monkeypatch.setattr(subprocess, "Popen", Mock(return_value=proc))
    monkeypatch.setattr(os, "killpg", Mock())
    return gw


def test_failed_enter_releases_gateway(gateway):
    def run(cmd, **kwargs):
        if cmd[1:3] == ["gateway", "add"]:
            return result(1, stderr="registration failed")
        return result()

    subprocess.run.side_effect = run
    with pytest.raises(GatewayError, match="registration failed"), gateway:
        pytest.fail("gateway started")
    proc = subprocess.Popen.return_value
    os.killpg.assert_called_once_with(proc.pid, signal.SIGTERM)
    proc.wait.assert_called_once()
    log = subprocess.Popen.call_args.kwargs["stdout"]
    assert log.closed
    assert not os.path.exists(log.name)
    assert all("settings" not in c.args[0] for c in subprocess.run.call_args_list)


def test_popen_failure_closes_log_and_removes_directory(gateway):
    subprocess.Popen.side_effect = OSError("could not start")
    with pytest.raises(OSError, match="could not start"):
        gateway.start()
    log = subprocess.Popen.call_args.kwargs["stdout"]
    assert log.closed
    assert not os.path.exists(os.path.dirname(log.name))


def test_second_start_keeps_first_gateway(gateway):
    gateway.start()
    state, proc, log = gateway.state, gateway.proc, gateway._log
    try:
        with pytest.raises(GatewayError, match="already"):
            gateway.start()
        assert gateway.state == state
        assert gateway.proc is proc and gateway._log is log
        assert not log.closed
        subprocess.Popen.assert_called_once()
        os.killpg.assert_not_called()
    finally:
        gateway.stop()
    assert log.closed and not state.exists()
    os.killpg.assert_called_once_with(proc.pid, signal.SIGTERM)


def test_failed_deletes_do_not_stop_cleanup(gateway):
    gateway.start()
    gateway.sandboxes.extend(["first", "second"])
    state, log = gateway.state, gateway._log
    subprocess.run.side_effect = [
        subprocess.TimeoutExpired("sandbox delete", 60),
        DEFAULT,
        result(1),
        DEFAULT,
        DEFAULT,
        result(stdout="No global settings"),
    ]
    report = gateway.stop()
    assert report["sandboxes_deleted"] == ["second"]
    assert report["settings_deleted"] == list(GATEWAY_SETTINGS)[1:]
    assert report["settings_after"] == "No global settings"
    assert any("first" in error for error in report["errors"])
    assert any("agent_policy_proposals_enabled" in error for error in report["errors"])
    assert report["gateway_exit"] == -signal.SIGTERM
    assert log.closed and not state.exists()


def test_evidence_failure_still_saves_next_file_and_removes_state(gateway, monkeypatch):
    gateway.start()
    state = gateway.state
    events = gateway.ocsf_jsonl_path()
    events.write_text("{}\n")
    save = Mock(wraps=gateway._save, side_effect=[OSError("write failed"), DEFAULT])
    monkeypatch.setattr(gateway, "_save", save)
    report = gateway.stop()
    assert any("gateway.log" in error for error in report["errors"])
    assert (gateway.evidence / events.name).read_text() == "{}\n"
    assert report["state_removed"] is True and not state.exists()


def test_signal_failure_still_closes_log_and_removes_state(gateway):
    gateway.start()
    state, log = gateway.state, gateway._log
    os.killpg.side_effect = PermissionError
    report = gateway.stop()
    assert report["errors"] and report["gateway_exit"] is None
    assert log.closed and not state.exists()
    with pytest.raises(GatewayError, match="already"):
        gateway.start()


def test_timeout_escalates_to_kill(gateway):
    gateway.start()
    proc = gateway.proc
    proc.wait.side_effect = [subprocess.TimeoutExpired("wait", 15), -signal.SIGKILL]
    gateway.stop()
    assert os.killpg.call_args_list == [
        call(proc.pid, signal.SIGTERM),
        call(proc.pid, signal.SIGKILL),
    ]


def test_failed_read_and_close_do_not_prevent_state_removal(gateway, monkeypatch):
    gateway.start()
    state = gateway.state
    gateway._log.close()
    monkeypatch.setattr(gateway, "_log", Mock(close=Mock(side_effect=OSError)))
    timeout = subprocess.TimeoutExpired("settings get", 120)
    subprocess.run.side_effect = [DEFAULT] * len(GATEWAY_SETTINGS) + [timeout]
    report = gateway.stop()
    assert any("settings get" in error for error in report["errors"])
    assert any("close" in error for error in report["errors"])
    assert report["gateway_exit"] == -signal.SIGTERM
    assert not state.exists()
    with pytest.raises(AssertionError):
        assert_settings_removed(report)


def test_failed_state_removal_is_reported_and_can_be_retried(gateway, monkeypatch):
    gateway.start()
    state = gateway.state
    with monkeypatch.context() as patch:
        patch.setattr("shutil.rmtree", Mock(side_effect=PermissionError))
        report = gateway.stop()
    assert report["errors"] and report["state_removed"] is False
    assert state.exists()
    with pytest.raises(GatewayError, match="already"):
        gateway.start()
    assert gateway.stop()["state_removed"] is True
    assert not state.exists()


def test_failed_settings_read_is_not_proof_of_removal(gateway):
    gateway.start()
    subprocess.run.side_effect = [DEFAULT] * len(GATEWAY_SETTINGS) + [result(1)]
    report = gateway.stop()
    with pytest.raises(AssertionError):
        assert_settings_removed(report)
    assert report["settings_after_returncode"] == 1
    assert report["errors"]
    assert report["state_removed"] is True


@pytest.mark.parametrize(
    "after",
    [
        "agent_policy_proposals_enabled: true\n"
        "proposal_approval_mode: unset\nocsf_json_enabled: true",
        "proposal_approval_mode = auto",
        "ocsf_json_enabled: unset\nocsf_json_enabled: true",
        "   \n",
    ],
)
def test_each_setting_must_be_absent_or_unset(gateway, after):
    gateway.start()
    subprocess.run.return_value = result(stdout=after)
    report = gateway.stop()
    with pytest.raises(AssertionError):
        assert_settings_removed(report)


def test_successful_settings_read_allows_absent_and_unset(gateway):
    gateway.start()
    subprocess.run.return_value = result(stdout="ocsf_json_enabled: <unset>")
    report = gateway.stop()
    assert_settings_removed(report)
    assert report["errors"] == []


def test_failed_docker_logs_is_not_an_empty_stream(gateway):
    gateway.sandboxes.append("box")
    container = result(stdout="supervisor\n")
    subprocess.run.side_effect = [container, container, result(1)]
    with pytest.raises(GatewayError, match="docker logs"):
        gateway.supervisor_ocsf_events("box")


def test_successful_empty_docker_logs(gateway):
    gateway.sandboxes.append("box")
    container = result(stdout="supervisor\n")
    subprocess.run.side_effect = [container, container, result()]
    assert gateway.supervisor_ocsf_events("box") == []
    assert subprocess.run.call_args.args[0] == ["docker", "logs", "supervisor"]


@pytest.mark.parametrize("separator", ["\u2028", "\u2029", "\x85"])
def test_gateway_records_keep_unicode_separators(gateway, separator):
    with gateway:
        events = [{"path": f"before{separator}after"}, {"path": "next"}]
        text = "\r\n".join(json.dumps(event, ensure_ascii=False) for event in events)
        gateway.ocsf_jsonl_path().write_text(text + "\n")
        assert gateway.gateway_ocsf_events() == events


def test_channel_uses_the_cli_client_identity_and_needs_a_started_gateway(tmp_path, monkeypatch):
    import grpc

    gw = Gateway(prefix=tmp_path, evidence=tmp_path / "evidence")
    with pytest.raises(GatewayError):
        gw.channel()
    gw.state = tmp_path / "state"
    tls = gw.state / "home/.local/state/openshell/tls"
    files = {"ca.crt": b"ca", "client/tls.crt": b"cli-crt", "client/tls.key": b"cli-key",
             "server/tls.crt": b"srv-crt", "server/tls.key": b"srv-key"}  # fmt: skip
    for rel, data in files.items():
        (tls / rel).parent.mkdir(parents=True, exist_ok=True)
        (tls / rel).write_bytes(data)
    seen = {}
    real = grpc.ssl_channel_credentials

    def creds(**kw):
        seen.update(kw)
        return real()

    monkeypatch.setattr(grpc, "ssl_channel_credentials", creds)
    with gw.channel() as ch:
        assert isinstance(ch, grpc.Channel)
    assert seen == {
        "root_certificates": b"ca",
        "private_key": b"cli-key",
        "certificate_chain": b"cli-crt",
    }


@pytest.fixture
def guarded(gateway, tmp_path, monkeypatch):
    gateway.guard_ledger = tmp_path / "private/ledger.db"
    gateway.ready_timeout = 0
    guard = Mock(pid=456, returncode=None)
    guard.poll.side_effect = lambda: guard.returncode
    guard.wait.side_effect = lambda timeout: setattr(guard, "returncode", -signal.SIGTERM)
    guard.listening = True
    guard.banner = "INFO gateway interceptors initialized bindings=18\n"

    def run(cmd, **kwargs):
        if cmd[1] == "generate-certs":
            client = Path(cmd[cmd.index("--output-dir") + 1]) / "client"
            client.mkdir()
            (client / "tls.key").touch()
            return result(stdout="private generator output")
        return result()

    def launch(cmd, *, stdout, **kwargs):
        if "services.guard.guard" in cmd:
            stdout.write("guard started\n")
            return guard
        stdout.write(guard.banner)
        stdout.flush()
        return DEFAULT

    subprocess.run.side_effect = run
    subprocess.Popen.side_effect = launch
    monkeypatch.setattr(
        Path, "is_socket", lambda path: guard.listening and path.name == "guard.sock"
    )
    return guard


def test_guard_starts_before_gateway_with_manifest_and_client_identity(gateway, guarded):
    with gateway:
        config = tomllib.loads((gateway.state / "gateway.toml").read_text())
        manifest = Path(__file__).resolve().parents[2] / "services/guard/manifest.toml"
        (expected,) = tomllib.loads(manifest.read_text())["openshell"]["gateway"]["interceptors"]
        sock = gateway.state / "guard/guard.sock"
        expected["grpc_endpoint"] = f"unix://{sock}"
        assert config["openshell"]["gateway"]["interceptors"] == [expected]
        assert len(expected["bindings"]) == 18
        assert stat.S_IMODE(sock.parent.stat().st_mode) == 0o700
        first, second = subprocess.Popen.call_args_list
        assert second.args[0][0] == str(gateway.gw_bin)
        cmd = first.args[0]
        assert cmd[0] == sys.executable
        assert cmd[cmd.index("-m") + 1] == "services.guard.guard"
        assert first.kwargs["stderr"] == subprocess.STDOUT
        assert "WITHDRAWAL_GUARD_TOKEN" not in first.kwargs["env"]
        tls = Path(gateway.env()["OPENSHELL_LOCAL_TLS_DIR"])
        assert stat.S_IMODE((tls / "client/tls.key").stat().st_mode) == 0o600
        for flag, value in {
            "--ledger": gateway.guard_ledger,
            "--listen": expected["grpc_endpoint"],
            "--gateway": f"127.0.0.1:{gateway.port}",
            "--gateway-ca": tls / "ca.crt",
            "--gateway-client-cert": tls / "client/tls.crt",
            "--gateway-client-key": tls / "client/tls.key",
        }.items():
            assert cmd[cmd.index(flag) + 1] == str(value)
        assert gateway.guard_ledger.is_file()


def test_guard_socket_timeout_prevents_gateway_launch(gateway, guarded):
    guarded.listening = False
    with pytest.raises(GatewayError, match="guard socket"), gateway:
        pytest.fail("started without a socket")
    subprocess.Popen.assert_called_once()
    assert guarded.wait.called and gateway.state is None


@pytest.mark.parametrize("banner", ["ready", "gateway interceptors initialized bindings=180"])
def test_guard_requires_init_line(gateway, guarded, banner):
    guarded.banner = banner
    with pytest.raises(GatewayError, match="bindings=18"), gateway:
        pytest.fail("accepted an unconfirmed interceptor")
    assert guarded.wait.called and gateway.state is None
    assert all("settings" not in c.args[0] for c in subprocess.run.call_args_list)


def test_guard_stop_saves_only_run_evidence_after_kill(gateway, guarded):
    decisions = gateway.guard_ledger.with_name("decisions.jsonl")
    decisions.parent.mkdir()
    decisions.write_text('{"decision_id":"previous"}\n')
    gateway.start()
    state = gateway.state
    line = '{"decision_id":"current","decision":"deny"}\n'

    def exit_guard(timeout):
        assert timeout > 0
        if guarded.wait.call_count == 1:
            raise subprocess.TimeoutExpired("guard", timeout)
        with decisions.open("a") as stream:
            stream.write(line)
        guarded.returncode = -signal.SIGKILL

    guarded.wait.side_effect = exit_guard
    report = gateway.stop()
    assert report["errors"] == []
    assert (gateway.evidence / "decisions.jsonl").read_text() == line
    assert (gateway.evidence / "guard.log").read_text() == "guard started\n"
    assert "private generator output" not in (gateway.evidence / "certs.txt").read_text()
    assert {p.name for p in gateway.evidence.iterdir()} == {
        "certs.txt",
        "gateway.log",
        "guard.log",
        "decisions.jsonl",
    }
    assert not state.exists() and gateway.guard_ledger.exists()
    assert report["guard_exit"] == -signal.SIGKILL
    assert os.killpg.call_args_list[-2:] == [
        call(guarded.pid, signal.SIGTERM),
        call(guarded.pid, signal.SIGKILL),
    ]


def test_guard_failed_start_keeps_diagnostics(gateway, guarded):
    guarded.returncode = 2
    with pytest.raises(GatewayError, match="guard exited"):
        gateway.start()
    assert (gateway.evidence / "guard.log").read_text() == "guard started\n"
    assert gateway.state is None


def test_guard_withdraw_and_restore_share_the_configured_ledger(tmp_path):
    ledger = tmp_path / "private/ledger.db"
    gw = Gateway(guard_ledger=ledger)
    args = ("pictures.example", 443, "GET", "/p/sample")
    rule_id = gw.withdraw(*args, reason="take back")
    with ledger_adapter.locked(ledger) as snapshot:
        assert snapshot.rules == {rule_id: [ledger_adapter.Rule(*args)]}
        assert snapshot.history[-1]["reason"] == "take back"
    assert gw.restore(rule_id, reason="allow again") == rule_id
    with ledger_adapter.locked(ledger) as snapshot:
        assert not snapshot.rules
        assert snapshot.history[-1]["reason"] == "allow again"


def test_guard_changes_require_a_ledger(gateway):
    with pytest.raises(GatewayError, match="guard_ledger"):
        gateway.withdraw("pictures.example", 443, "GET", "/p/sample", reason="take back")
    with pytest.raises(GatewayError, match="guard_ledger"):
        gateway.restore("w-1", reason="allow again")


def test_guard_join_requires_the_same_denial_in_both_logs(tmp_path):
    from tests.live.test_guarded_gateway import assert_denial

    row = {
        "binding_id": "validate-UpdateConfig",
        "decision": "deny",
        "matched_rule_id": "w-1",
        "decision_id": "current",
    }
    decisions = tmp_path / "decisions.jsonl"
    decisions.write_text(json.dumps(row) + "\n")
    log = tmp_path / "gateway.log"
    line = 'decision="deny" log_annotations={"decision_id": "current"}'
    log.write_text(line)
    assert_denial(tmp_path, "w-1")
    for wrong in (
        line.replace("current", "earlier") + " other=current",
        line.replace("deny", "allow"),
        line.replace("log_annotations", "metadata"),
        line.replace(" log_annotations", "\nlog_annotations"),
    ):
        log.write_text(wrong)
        with pytest.raises(AssertionError):
            assert_denial(tmp_path, "w-1")
    log.write_text(line)
    for field in row:
        decisions.write_text(json.dumps({**row, field: "different"}) + "\n")
        with pytest.raises(AssertionError):
            assert_denial(tmp_path, "w-1")
