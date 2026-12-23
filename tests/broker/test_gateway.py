"""Gateway lifecycle and evidence checks without a running gateway or Docker."""

import fcntl
import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
import tomllib
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import DEFAULT, MagicMock, Mock, call

import grpc
import pytest

from services.broker.gateway import (
    GATEWAY_SETTINGS,
    Gateway,
    GatewayError,
    remove_sandbox_containers,
)
from services.broker.takeback import TakeBack
from services.guard import guard as service
from services.guard import ledger_adapter
from services.ledger import Ledger
from tests.broker.test_gateway_boot import assert_settings_removed


def result(code=0, stdout="", stderr=""):
    return subprocess.CompletedProcess([], code, stdout, stderr)


@pytest.fixture
def gateway(tmp_path, monkeypatch):
    gw = Gateway(prefix=tmp_path, evidence=tmp_path / "evidence")
    gw.cli.parent.mkdir()
    gw.cli.touch()
    gw.gw_bin.touch()
    mkdtemp = tempfile.mkdtemp
    monkeypatch.setattr(tempfile, "mkdtemp", lambda **kwargs: mkdtemp(dir=tmp_path))
    monkeypatch.setattr(subprocess, "run", Mock(return_value=result()))
    proc = Mock(pid=123, returncode=None)
    proc.poll.side_effect = lambda: proc.returncode
    proc.wait.side_effect = lambda timeout: setattr(proc, "returncode", -signal.SIGTERM)
    monkeypatch.setattr(subprocess, "Popen", Mock(return_value=proc))
    monkeypatch.setattr(os, "killpg", Mock())
    return gw


@pytest.mark.parametrize("left", ["", "b" * 64 + "\n"])
def test_remove_sandbox_containers_believes_only_the_list(monkeypatch, left):
    ours = ["--filter", "label=openshell.ai/managed-by=openshell"]
    found = ["a" * 64, "b" * 64]
    run = Mock(side_effect=[result(stdout="\n".join(found)), result(1), result(stdout=left)])
    monkeypatch.setattr(subprocess, "run", run)
    if left:
        with pytest.raises(GatewayError, match="1 sandbox containers remain"):
            remove_sandbox_containers()
    else:
        assert remove_sandbox_containers() == found
    listed = ["docker", "ps", "-aq", "--no-trunc", *ours]
    assert [c.args[0] for c in run.call_args_list] == [
        listed,
        ["docker", "rm", "-f", *found],
        listed,
    ]


def test_remove_sandbox_containers_removes_nothing_when_nothing_is_left(monkeypatch):
    run = Mock(return_value=result())
    monkeypatch.setattr(subprocess, "run", run)
    assert remove_sandbox_containers() == []
    run.assert_called_once()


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


def test_owner_can_reserve_the_same_home_before_start(gateway):
    home = gateway.reserve_home()
    try:
        with gateway:
            assert Path(gateway.env()["HOME"]) == home
    finally:
        gateway.stop()
    assert not home.exists()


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


def test_signal_failure_closes_log_and_keeps_gateway_state_until_retry(gateway):
    gateway.start()
    state, log = gateway.state, gateway._log
    os.killpg.side_effect = PermissionError
    report = gateway.stop()
    assert report["errors"] and report["gateway_exit"] is None
    assert log.closed and state.is_dir() and not report["state_removed"]
    assert report["state_retained"] == str(state)
    assert any("gateway still running" in e and "Retry stop()" in e for e in report["errors"])
    with pytest.raises(GatewayError, match="already"):
        gateway.start()
    os.killpg.side_effect = None
    assert gateway.stop()["state_removed"]
    assert not state.exists()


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
    assert report["state_retained"] == str(state)
    assert state.exists()
    with pytest.raises(GatewayError, match="already"):
        gateway.start()
    assert gateway.stop()["state_removed"] is True
    assert not state.exists()


def test_read_only_profile_copies_are_removed_with_the_state(gateway, tmp_path):
    # deploy.sh installs the release read-only and copytree keeps those modes, so a
    # helper profile inside the state holds r-x skill folders (su-worker, MD02 2026-12-19).
    gateway.start()
    state = gateway.state
    skills = state / "home" / ".openclaw-helper-1" / "workspace" / "skills" / "make-card"
    skills.mkdir(parents=True)
    (skills / "SKILL.md").write_text("skill\n")
    outside = tmp_path / "outside"
    outside.mkdir(mode=0o500)
    (skills / "link").symlink_to(outside)
    (skills / "SKILL.md").chmod(0o444)
    skills.chmod(0o555)
    skills.parent.chmod(0o555)
    report = gateway.stop()
    assert report["errors"] == [] and report["state_removed"] is True
    assert not state.exists()
    # The cleanup never follows a link out of the state.
    assert stat.S_IMODE(outside.stat().st_mode) == 0o500


def test_state_removal_never_walks_through_a_linked_root(tmp_path):
    from services.broker.gateway import _remove_tree

    outside = tmp_path / "outside"
    (outside / "sub").mkdir(parents=True)
    (outside / "sub").chmod(0o555)
    root = tmp_path / "state"
    root.symlink_to(outside, target_is_directory=True)
    with pytest.raises(OSError):
        _remove_tree(root)
    assert stat.S_IMODE((outside / "sub").stat().st_mode) == 0o555
    (outside / "sub").chmod(0o755)


@pytest.mark.parametrize("root_mode,child_mode", [(0o444, 0o755), (0o755, 0o644), (0o555, 0o444)])
def test_state_removal_restores_owner_access_root_first(tmp_path, root_mode, child_mode):
    from services.broker.gateway import _remove_tree

    root = tmp_path / "state"
    child = root / "home" / "skills"
    child.mkdir(parents=True)
    (child / "SKILL.md").write_text("x")
    child.chmod(child_mode)
    root.chmod(root_mode)
    _remove_tree(root)
    assert not root.exists()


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
    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    guard.banner = (
        f"{stamp}  INFO openshell_gateway_interceptors::plan: "
        "gateway interceptors initialized bindings=18 profile_sources=0\n"
    )
    handler = service.Guard(None)
    guard.describe.side_effect = lambda request, timeout: handler.Describe(request, None)
    channel = MagicMock()
    channel.__enter__.return_value.unary_unary.return_value = guard.describe
    monkeypatch.setattr(grpc, "insecure_channel", Mock(return_value=channel))

    def run(cmd, **kwargs):
        if cmd[1] == "generate-certs":
            client = Path(cmd[cmd.index("--output-dir") + 1]) / "client"
            client.mkdir()
            (client / "tls.key").touch()
            return result(stdout="private generator output")
        return result()

    guard.drop_lock = False
    held = []
    proc = subprocess.Popen.return_value

    def exit_gateway(timeout):
        proc.returncode = -signal.SIGTERM
        if held:
            os.close(held.pop())

    proc.wait.side_effect = exit_gateway

    def launch(cmd, *, stdout, pass_fds=(), **kwargs):
        if "services.guard.guard" in cmd:
            assert not pass_fds
            stdout.write("guard started\n")
            return guard
        if pass_fds:
            (fd,) = pass_fds
            held.append(os.dup(fd))
            if guard.drop_lock:
                os.close(held.pop())
        stdout.write(guard.banner)
        stdout.flush()
        return DEFAULT

    subprocess.run.side_effect = run
    subprocess.Popen.side_effect = launch
    monkeypatch.setattr(
        Path, "is_socket", lambda path: guard.listening and path.name == "guard.sock"
    )
    yield guard
    for fd in held:
        os.close(fd)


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
        assert gateway.guarded and gateway.guard_alive()
        grpc.insecure_channel.assert_called_with(expected["grpc_endpoint"])
        assert 0 < guarded.describe.call_args.kwargs["timeout"] <= 2
        with pytest.raises(AttributeError):
            gateway.guarded = False
    assert not gateway.guarded and not gateway.guard_alive()
    assert json.loads((gateway.evidence / "mode.json").read_text()) == {
        "guarded": True,
        "bindings": 18,
    }


def test_unguarded_mode_is_explicit(gateway):
    with gateway:
        assert not gateway.guarded and not gateway.guard_alive()
        assert json.loads((gateway.evidence / "mode.json").read_text()) == {
            "guarded": False,
            "bindings": 0,
        }


@pytest.mark.parametrize("child", ["gateway", "guard"])
def test_child_exits_during_describe(gateway, guarded, child):
    with gateway:
        proc = gateway.proc if child == "gateway" else guarded
        describe = guarded.describe.side_effect

        def exit_during_describe(request, timeout):
            proc.returncode = 1
            return describe(request, timeout)

        guarded.describe.side_effect = exit_during_describe
        guarded.describe.reset_mock()
        assert not gateway.guard_alive()
        assert not gateway.guard_alive() and not gateway.guarded
        guarded.describe.assert_called_once()


@pytest.mark.parametrize("failure", ["exit", "socket", "describe"])
def test_guard_loss_blocks_owner_changes(gateway, guarded, failure):
    args = ("pictures.example", 443, "GET", "/p/sample")
    with gateway:
        rule_id = gateway.withdraw(*args, reason="take back")
        if failure == "exit":
            guarded.returncode = 1
        elif failure == "socket":
            guarded.listening = False
        else:
            guarded.describe.side_effect = grpc.RpcError()
        with pytest.raises(GatewayError, match="restart"):
            gateway.restore(rule_id, reason="allow again")
        with pytest.raises(GatewayError, match="restart"):
            gateway.withdraw(*args, reason="take back again")
        assert not gateway.guard_alive() and not gateway.guarded
        with ledger_adapter.locked(gateway.guard_ledger) as snapshot:
            assert list(snapshot.rules) == [rule_id]
            assert len(snapshot.history) == 1


def test_ledger_alone_does_not_enable_changes(gateway, guarded):
    with pytest.raises(GatewayError, match="restart"):
        gateway.withdraw("pictures.example", 443, "GET", "/p/sample", reason="take back")
    assert not gateway.guard_ledger.exists()


def test_failed_first_mode_write_cannot_inherit_guarded_mode(gateway, monkeypatch):
    gateway._save_mode(True)
    mode = gateway.evidence / "mode.json"
    assert json.loads(mode.read_text())["guarded"]

    def fail_write(guarded):
        assert not guarded and not mode.exists()
        raise OSError("mode write failed")

    monkeypatch.setattr(gateway, "_save_mode", fail_write)
    with pytest.raises(OSError, match="mode write failed"):
        gateway.start()
    assert not mode.exists()
    subprocess.Popen.assert_not_called()


def test_guard_exits_while_saving_mode(gateway, guarded, monkeypatch):
    save = gateway._save_mode

    def save_and_exit(enabled):
        save(enabled)
        if enabled:
            guarded.returncode = 1

    monkeypatch.setattr(gateway, "_save_mode", save_and_exit)
    with pytest.raises(GatewayError, match="guard"), gateway:
        pytest.fail("startup accepted a dead guard")
    mode = gateway.evidence / "mode.json"
    assert json.loads(mode.read_text()) == {"guarded": False, "bindings": 0}
    assert gateway.state is None


@pytest.mark.parametrize("can_rewrite", [True, False])
def test_exception_after_positive_mode_clears_it(gateway, guarded, monkeypatch, can_rewrite):
    mode = gateway.evidence / "mode.json"
    save = gateway._save_mode

    def fail_after_save(enabled):
        if not enabled and not can_rewrite and gateway.proc is not None:
            raise OSError("cannot replace mode")
        save(enabled)
        if enabled:
            raise OSError("after positive mode")

    monkeypatch.setattr(gateway, "_save_mode", fail_after_save)
    with pytest.raises(OSError, match="after positive mode"):
        gateway.start()
    assert not mode.exists() or not json.loads(mode.read_text())["guarded"]
    assert gateway.state is None


def test_unresponsive_guard_fails_startup(gateway, guarded):
    mode = gateway.evidence / "mode.json"
    mode.parent.mkdir()
    mode.write_text(json.dumps({"guarded": True, "bindings": 18}))
    guarded.describe.side_effect = grpc.RpcError()
    with pytest.raises(GatewayError, match="guard"), gateway:
        pytest.fail("guard was unreachable")
    assert not gateway.guarded
    assert json.loads(mode.read_text()) == {"guarded": False, "bindings": 0}


def test_guard_socket_timeout_prevents_gateway_launch(gateway, guarded):
    guarded.listening = False
    with pytest.raises(GatewayError, match="guard socket"), gateway:
        pytest.fail("started without a socket")
    subprocess.Popen.assert_called_once()
    assert guarded.wait.called and gateway.state is None


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("bindings=18", "bindings=180"),
        ("bindings=18", "bindings=18.5"),
        ("::plan", "::runtime"),
        ("profile_sources=0", "profile_sources=0 extra"),
        ("", "prefix "),
    ],
)
def test_guard_requires_init_line(gateway, guarded, old, new):
    guarded.banner = guarded.banner.replace(old, new, 1)
    with pytest.raises(GatewayError, match="bindings=18"), gateway:
        pytest.fail("accepted an unconfirmed interceptor")
    assert guarded.wait.called and gateway.state is None
    assert all("settings" not in c.args[0] for c in subprocess.run.call_args_list)


def test_guard_banner_can_appear_between_other_lines(gateway, guarded):
    guarded.banner = "before\n" + guarded.banner + "after\n"
    with gateway:
        assert gateway.guarded


@pytest.mark.parametrize("lost", [signal.SIGTERM, signal.SIGKILL])
def test_guard_exit_during_signal_is_clean(gateway, guarded, lost):
    gateway.start()

    def signal_group(pid, sig):
        if pid == guarded.pid and sig == lost:
            guarded.returncode = 0
            raise ProcessLookupError

    os.killpg.side_effect = signal_group
    if lost == signal.SIGKILL:
        guarded.wait.side_effect = [subprocess.TimeoutExpired("guard", 15), 0]
    else:
        guarded.wait.side_effect = None
    report = gateway.stop()
    assert report["errors"] == []
    assert report["guard_exit"] == 0 and report["state_removed"]


def test_running_guard_keeps_state_until_retry(gateway, guarded):
    gateway.start()
    state = gateway.state
    guarded.wait.side_effect = subprocess.TimeoutExpired("guard", 15)
    report = gateway.stop()
    assert report["guard_exit"] is None
    assert not report["state_removed"] and state.is_dir()
    assert any("guard still running" in error for error in report["errors"])
    assert report["decisions_copy"] == "deferred until guard exits"
    assert report["state_retained"] == str(state)
    assert not gateway.guarded
    decisions = gateway.guard_ledger.with_name("decisions.jsonl")
    decisions.write_text("{}\n")
    guarded.returncode = -signal.SIGKILL
    assert gateway.stop()["state_removed"]
    assert not state.exists()
    assert (gateway.evidence / decisions.name).read_text() == "{}\n"


def test_shared_evidence_directory_reports_skipped_copy(gateway, guarded):
    gateway.evidence = gateway.guard_ledger.parent
    decisions = gateway.evidence / "decisions.jsonl"
    gateway.evidence.mkdir()
    decisions.write_text('{"decision_id":"previous"}\n')
    gateway.start()
    report = gateway.stop()
    assert not report["errors"]
    assert report["decisions_copy"] == "skipped because evidence and ledger share a directory"
    assert decisions.read_text() == '{"decision_id":"previous"}\n'


def test_evidence_is_private_even_when_overwriting(gateway, guarded):
    with gateway:
        gateway.ocsf_jsonl_path().write_text("{}\n")
        gateway.guard_ledger.with_name("decisions.jsonl").write_text("{}\n")
        old = gateway.evidence / "gateway.log"
        old.touch()
        old.chmod(0o644)
    for name in ("gateway.log", "guard.log", "gateway-ocsf.jsonl", "decisions.jsonl"):
        path = gateway.evidence / name
        assert path.read_text()
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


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
    assert report["decisions_copy"] == "saved"
    assert (gateway.evidence / "decisions.jsonl").read_text() == line
    assert (gateway.evidence / "guard.log").read_text() == "guard started\n"
    assert "private generator output" not in (gateway.evidence / "certs.txt").read_text()
    assert {p.name for p in gateway.evidence.iterdir()} == {
        "certs.txt",
        "mode.json",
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


def test_guard_withdraw_and_restore_share_the_configured_ledger(
    gateway, guarded, tmp_path, monkeypatch
):
    ledger = tmp_path / "private/ledger.db"
    monkeypatch.chdir(tmp_path)
    gw = Gateway(prefix=gateway.prefix, guard_ledger=Path("private/ledger.db"))
    monkeypatch.chdir(gateway.cli.parent)
    with gw:
        assert gw.guard_ledger == ledger
        cmd = subprocess.Popen.call_args_list[0].args[0]
        assert cmd[cmd.index("--ledger") + 1] == str(ledger)
        monkeypatch.chdir(tmp_path / "private")
        cleanup = Mock()
        monkeypatch.setattr(TakeBack, "run", cleanup)
        check_owner_changes(gw, ledger)
        cleanup.assert_not_called()


def check_owner_changes(gw, ledger):
    picture = "ab" * 32
    with closing(Ledger(ledger)) as workshop:
        workshop.grant(picture)
    args = ("pictures.example", 443, "GET", "/p/sample")
    rule_id = gw.withdraw(*args, reason="take back")
    with ledger_adapter.locked(ledger) as snapshot:
        assert snapshot.rules == {rule_id: [ledger_adapter.Rule(*args)]}
        asset, _ = snapshot.owners[rule_id]
        assert asset == snapshot.history[-1]["asset_id"] and asset != picture
        assert snapshot.history[-1]["reason"] == "take back"
    assert gw.restore(rule_id, reason="allow again") == rule_id
    with ledger_adapter.locked(ledger) as snapshot:
        assert not snapshot.rules
        assert snapshot.history[-1]["reason"] == "allow again"


@pytest.mark.parametrize("action", ["withdraw", "restore"])
@pytest.mark.parametrize("during", ["lock", "BEGIN IMMEDIATE", "INSERT INTO guard_history"])
def test_guard_exit_aborts_owner_transaction(gateway, guarded, monkeypatch, action, during):
    args = ("pictures.example", 443, "GET", "/p/sample")
    with gateway:
        rule_id = gateway.withdraw(*args, reason="initial withdrawal")
        with ledger_adapter.locked(gateway.guard_ledger) as before:
            assert rule_id in before.rules

        flock = ledger_adapter.fcntl.flock
        owner = ledger_adapter._OwnerLedger
        snapshot = Mock(wraps=ledger_adapter._snapshot)

        def wait_for_lock(fd, operation):
            guarded.returncode = 1
            flock(fd, operation)

        def trace(sql):
            if sql.startswith(during):
                guarded.returncode = 1

        def trace_owner(path):
            ledger = owner(path)
            ledger.db.set_trace_callback(trace)
            return ledger

        with monkeypatch.context() as patch:
            patch.setattr(ledger_adapter, "_snapshot", snapshot)
            if during == "lock":
                patch.setattr(ledger_adapter.fcntl, "flock", wait_for_lock)
            else:
                patch.setattr(ledger_adapter, "_OwnerLedger", trace_owner)
            with pytest.raises(GatewayError, match="restart"):
                if action == "withdraw":
                    gateway.withdraw(*args, reason="second withdrawal")
                else:
                    gateway.restore(rule_id, reason="allow again")
        assert guarded.returncode == 1
        if during != "INSERT INTO guard_history":
            snapshot.assert_not_called()
        with ledger_adapter.locked(gateway.guard_ledger) as after:
            assert after == before


def test_owner_changes_refuse_a_different_ledger(gateway, guarded, tmp_path):
    original = gateway.guard_ledger
    other = tmp_path / "other.db"
    args = ("pictures.example", 443, "GET", "/p/sample")
    with gateway:
        rule_id = gateway.withdraw(*args, reason="take back")
        gateway.guard_ledger = other
        with pytest.raises(GatewayError, match="restart"):
            gateway.withdraw(*args, reason="take back again")
        with pytest.raises(GatewayError, match="restart"):
            gateway.restore(rule_id, reason="allow again")
        assert not other.exists()
        with ledger_adapter.locked(original) as snapshot:
            assert list(snapshot.rules) == [rule_id]
            assert len(snapshot.history) == 1


def test_guard_uses_resolved_ledger_and_refuses_retargeted_link(gateway, guarded, tmp_path):
    original = gateway.guard_ledger
    with ledger_adapter.locked(original, initialize=True) as snapshot:
        assert not snapshot.rules
    link = tmp_path / "ledger-link"
    link.symlink_to(original)
    gateway.guard_ledger = link
    with gateway:
        cmd = subprocess.Popen.call_args_list[0].args[0]
        assert cmd[cmd.index("--ledger") + 1] == str(original.resolve())
        link.unlink()
        link.symlink_to(tmp_path / "other.db")
        with pytest.raises(GatewayError, match="restart"):
            gateway.withdraw("pictures.example", 443, "GET", "/p/sample", reason="take back")
        assert not link.exists()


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


def test_gateway_lock_excludes_a_second_harness_until_exit(gateway, guarded):
    from services.broker.settle import writes_in_flight

    other = Gateway(prefix=gateway.prefix, guard_ledger=gateway.guard_ledger)
    with gateway:
        with pytest.raises(GatewayError, match="gateway.lock"), other:
            pytest.fail("two gateways started")
        assert subprocess.Popen.call_count == 2
        path, offset = gateway.decisions_since
        assert offset == 0
        assert stat.S_IMODE(path.with_name("gateway.lock").stat().st_mode) == 0o600
        path.write_text('{"decision":"allow","decision_id":"ab"}\n')
        assert writes_in_flight(path, gateway.state / "gateway.log", offset) == ["ab"]
        with pytest.raises(AttributeError):
            gateway.decisions_since = None
    assert gateway.decisions_since is None
    guarded.returncode = subprocess.Popen.return_value.returncode = None
    with other:
        assert other.decisions_since == (path, path.stat().st_size)
        assert writes_in_flight(path, other.state / "gateway.log", other.decisions_since[1]) == []


def test_gateway_lock_dropped_by_child_fails_startup(gateway, guarded):
    guarded.drop_lock = True
    with pytest.raises(GatewayError, match="gateway.lock"), gateway:
        pytest.fail("gateway dropped the lock")
    assert gateway.state is None and guarded.wait.called
    assert subprocess.Popen.return_value.wait.called


@pytest.mark.live
def test_real_gateway_keeps_the_lock(tmp_path):
    ledger = tmp_path / "ledger.db"
    lock = tmp_path / "gateway.lock"
    with Gateway(guard_ledger=ledger) as gw:
        assert gw.guarded
        with lock.open("rb") as probe, pytest.raises(BlockingIOError):
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
    with lock.open("rb") as probe:
        fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_create_sandbox_refuses_a_name_openshell_would_reject(gateway):
    # openshell 0.1.12 on su-worker: "name exceeds maximum length (21 > 19)".
    with pytest.raises(GatewayError, match="19"):
        gateway.create_sandbox("su-infra-978ff5e0cde7", "image", Path("policy.yaml"))
    assert not subprocess.run.called
    assert gateway.sandboxes == []
