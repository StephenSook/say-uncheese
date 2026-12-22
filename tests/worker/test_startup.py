"""Check worker startup with a fake credential and a real private ledger."""

import os
import secrets
import socket
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

DEPLOY = Path(__file__).resolve().parents[2] / "deploy"


@pytest.mark.parametrize(
    "setting",
    [
        "SystemCallFilter=@system-service",
        # OpenClaw's owner send needs /proc/sys/kernel/random/boot_id. ProtectProc stays.
        "ProcSubset=all",
        "ProtectProc=invisible",
        "ProtectKernelTunables=yes",
        "RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX",
    ],
)
def test_worker_restrictions(setting):
    lines = (DEPLOY / "systemd/say-uncheese-worker.service").read_text().splitlines()
    prefix = setting.partition("=")[0] + "="
    assert [line for line in lines if line.startswith(prefix)] == [setting]


@pytest.mark.parametrize(
    ("directive", "details"),
    [
        ("RestrictAddressFamilies", ("AF_NETLINK", "networkInterfaces()", "ERR_SYSTEM_ERROR")),
        ("SystemCallFilter", ("availableParallelism()", "totalmem()", "docker ps", "gateway")),
        ("ProcSubset", ("boot_id", "cannot verify Gateway ownership", "ProtectProc=invisible")),
    ],
)
def test_restriction_notes(directive, details):
    lines = (DEPLOY / "systemd/say-uncheese-worker.service").read_text().splitlines()
    index = next(i for i, line in enumerate(lines) if line.startswith(directive + "="))
    note = lines[index - 1]
    assert note.startswith("# ") and all(detail in note for detail in details)


def test_gateway_temp_directory():
    lines = (DEPLOY / "systemd/say-uncheese-worker.service").read_text().splitlines()
    for setting in (
        "PrivateTmp=no",
        "ReadWritePaths=/opt/say-uncheese/state/picture/picture /opt/say-uncheese/state/gw /tmp",
    ):
        reason = lines[lines.index(setting) - 1]
        assert reason.startswith("#") and "OpenShell" in reason and "/tmp" in reason


def test_worker_recovery_wait():
    unit = (DEPLOY / "systemd/say-uncheese-worker.service").read_text()
    assert "Type=notify" in unit.splitlines()
    assert [line for line in unit.splitlines() if line.startswith("ExecStartPost=")] == [
        "ExecStartPost=+/usr/bin/chgrp -h uncheese-rpc /run/say-uncheese "
        "/run/say-uncheese/worker.sock"
    ]
    timeout = next(line for line in unit.splitlines() if line.startswith("TimeoutStartSec="))
    assert int(timeout.partition("=")[2]) > 120


def deploy_wait():
    script = (DEPLOY / "deploy.sh").read_text()
    wait = script.split("systemctl restart say-uncheese-worker.service || return 1\n")[1]
    return wait.split("systemctl restart say-uncheese-api.service")[0]


def test_deploy_socket_wait():
    # Only execute the wait loop. Simulate a socket appearing at the deadline.
    stubs = """
    elapsed=0
    sleep() { elapsed=$((elapsed + $1)); }
    test() { [[ "$1" = -S && "$elapsed" = 120 ]]; }
    wait_for_socket() {
    """
    program = stubs + deploy_wait() + '\n}\nwait_for_socket\n[[ "$elapsed" = 120 ]]'
    subprocess.run(["bash", "-ec", program], check=True)


def test_deploy_refuses_socket_symlink(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    wait = deploy_wait().replace("/run/say-uncheese/worker.sock", '"$1"')
    # Model -S following the link. Leave the symlink check to Bash.
    stubs = 'test() { [[ "$1" = -S && "$2" -ef real.sock ]]; }\nsleep() { :; }\n'
    program = stubs + "check() {\n" + wait + '\n}\ncheck "$1"'
    Path("real.sock").touch()
    Path("link.sock").symlink_to("real.sock")
    for path, expected in (("real.sock", 0), ("link.sock", 1), ("missing.sock", 1)):
        result = subprocess.run(["bash", "-ec", program, "check", path], capture_output=True)
        assert result.returncode == expected, path


@pytest.mark.parametrize("address", ["/run/notify", "@notify"])
def test_ready_after_listen(tmp_path, monkeypatch, address):
    from services.worker import __main__ as worker

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SAY_UNCHEESE_WORKER_SOCKET", "worker.sock")
    monkeypatch.setenv("SAY_UNCHEESE_API_UID", "42")
    monkeypatch.setenv("NOTIFY_SOCKET", address)
    tx, rx = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
    rx.setblocking(False)
    listening = False

    def listen(sock, backlog):
        nonlocal listening
        assert Path("worker.sock").stat().st_mode & 0o777 == 0o660
        with pytest.raises(BlockingIOError):
            rx.recv(64)
        listening = True

    def sendto(sock, data, destination):
        assert listening
        assert sock.family == socket.AF_UNIX and sock.type == socket.SOCK_DGRAM
        assert os.fsencode(destination) == os.fsencode(address.replace("@", "\0"))
        return tx.send(data)

    def serve(server):
        assert rx.recv(64) == b"READY=1"
        with pytest.raises(BlockingIOError):
            rx.recv(64)

    with (
        tx,
        rx,
        patch.object(socket.socket, "sendto", sendto),
        patch.object(worker, "build_service"),
        patch.object(worker.signal, "signal"),
        patch.object(socket.socket, "bind", lambda sock, path: Path(path).touch()),
        patch.object(socket.socket, "listen", listen),
        patch.object(worker.WorkerServer, "serve_forever", serve),
        patch("services.worker.runtime.stop_workshops"),
    ):
        worker.main()


@pytest.mark.parametrize("uid", ["exception-marker", "42"])
def test_startup_stderr(uid, tmp_path):
    # A bad UID appears in int's error. A valid UID reaches the live mode check.
    result = subprocess.run(
        [sys.executable, "-B", "-m", "services.worker"],
        cwd=DEPLOY.parent,
        env={
            "SAY_UNCHEESE_WORKER_SOCKET": str(tmp_path / "worker.sock"),
            "SAY_UNCHEESE_API_UID": uid,
            "SAY_UNCHEESE_ENVIRONMENT": "environment-marker",
        },
        capture_output=True,
        timeout=10,
    )
    assert result.returncode == 1
    assert result.stdout == b""
    assert result.stderr == b"startup ValueError\n"


def test_startup_import_failure():
    program = """
import runpy
import sys
sys.modules["services.worker.server"] = None
runpy.run_module("services.worker", run_name="__main__")
"""
    result = subprocess.run(
        [sys.executable, "-B", "-c", program],
        cwd=DEPLOY.parent,
        env={},
        capture_output=True,
        timeout=10,
    )
    assert result.returncode == 1
    assert result.stderr == b"startup ModuleNotFoundError\n"


def test_build_duration(tmp_path, monkeypatch, capsys):
    from services.worker import __main__ as worker

    def before_listen():
        assert capsys.readouterr().err == ""

    monkeypatch.setenv("SAY_UNCHEESE_WORKER_SOCKET", str(tmp_path / "worker.sock"))
    monkeypatch.setenv("SAY_UNCHEESE_API_UID", "42")
    with (
        patch("time.monotonic", side_effect=[10.0, 52.25]),
        patch.object(worker, "build_service"),
        patch.object(worker, "WorkerServer") as factory,
        patch.object(worker.signal, "signal"),
        patch("services.worker.runtime.stop_workshops"),
    ):
        server = factory.return_value.__enter__.return_value
        server.server_bind.side_effect = (tmp_path / "worker.sock").touch
        server.server_activate.side_effect = before_listen
        worker.main()
    assert capsys.readouterr().err == "build_service 42.250s\n"


@pytest.mark.parametrize("blank", [False, True])
def test_missing_credential(monkeypatch, tmp_path, blank):
    from services.worker.__main__ import build_service

    monkeypatch.setenv("SAY_UNCHEESE_ENVIRONMENT", "live")
    monkeypatch.setenv("SAY_UNCHEESE_MODEL_ROUTE", "requesty")
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    if blank:
        (tmp_path / "requesty-api-key").touch()
    with pytest.raises(ValueError, match="requesty-api-key"):
        build_service()


def test_worker_sweeps_under_lock_before_ready_room(tmp_path, monkeypatch, capsys):
    import fcntl
    from types import SimpleNamespace
    from unittest.mock import Mock

    from services.broker import gateway
    from services.worker import __main__ as worker
    from services.worker import runtime
    from services.workshop.config import Config

    config = Config(
        tmp_path / "origin", "pictures.example.org", tmp_path / "rooms", ready_room=True
    )
    settings = SimpleNamespace(config=config, helper_count=1)
    events = []
    flock = fcntl.flock

    def lock(fd, flags):
        flock(fd, flags)
        events.append("lock")

    def sweep():
        with (config.evidence_root / ".worker.lock").open() as probe:
            with pytest.raises(BlockingIOError):
                flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        events.append("sweep")
        return 2

    made = []

    def environment(wid, path, settings):
        made.append(gateway.Gateway(prefix=tmp_path))
        made[-1].reserve_home()
        events.append("home")
        env = Mock()
        env.boot.return_value = ["helper-1"]
        return env

    monkeypatch.setattr(worker, "load_credentials", lambda: None)
    monkeypatch.setattr(runtime.LiveSettings, "from_env", lambda: settings)
    monkeypatch.setattr(runtime, "LiveEnvironment", environment)
    monkeypatch.setattr(gateway, "STATE_ROOT", tmp_path)
    monkeypatch.setattr(gateway, "sweep_stale_state", sweep, raising=False)
    monkeypatch.setattr(fcntl, "flock", lock)
    service = worker.build_service()
    try:
        assert events == ["lock", "sweep", "home"]
        assert capsys.readouterr() == ("", "stale state removed: 2\n")
    finally:
        runtime.stop_workshops(service)
        for gw in made:
            gw.stop()


def test_worker_sweep_failure_does_not_stop_startup(monkeypatch, capsys):
    from services.broker import gateway
    from services.worker import __main__ as worker

    def broken():
        raise RuntimeError("/tmp/su.secret0")

    monkeypatch.setattr(gateway, "sweep_stale_state", broken)
    worker._sweep_state()
    out, err = capsys.readouterr()
    assert (out, err) == ("", "stale state sweep failed: RuntimeError\n")


def test_worker_only_credential(tmp_path, monkeypatch, capsys):
    from services.broker import gateway
    from services.worker.__main__ import build_service
    from services.worker.runtime import stop_workshops

    monkeypatch.setattr(gateway, "STATE_ROOT", tmp_path)

    for name, value in {
        "ENVIRONMENT": "live",
        "ORIGIN_ROOT": str(tmp_path / "origin"),
        "EVIDENCE_ROOT": str(tmp_path / "evidence"),
        "PICTURE_ADMIN": "http://127.0.0.1:8090",
        "PICTURE_HOST": "pictures.example.org",
        "BACKGROUND_HOST": "backgrounds.example.org",
        "MODEL_ROUTE": "requesty",
    }.items():
        monkeypatch.setenv("SAY_UNCHEESE_" + name, value)
    monkeypatch.delenv("PICTURE_ADMIN_TOKEN", raising=False)
    admin = secrets.token_urlsafe()
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    marker = secrets.token_hex()
    monkeypatch.setenv("REQUESTY_API_KEY", "")

    def read(path):
        if path == tmp_path / "picture.env":
            return f"PICTURE_ADMIN_TOKEN={admin}\n"
        assert path == tmp_path / "requesty-api-key"
        return marker + "\n"

    with patch.object(Path, "read_text", read):
        service = build_service()
    try:
        if (
            os.environ.get("REQUESTY_API_KEY") != marker
            or service.factory("room", tmp_path / "ledger.db").admin.token != admin
        ):
            pytest.fail("The hosted worker did not load its credential")
        service.create("room", None)
        asset = service.put_picture("room", b"picture")
        picture = service.origin._path(asset)
        assert picture.stat().st_mode & 0o777 == 0o640
        assert picture.read_bytes() == b"picture"
        files = [p for p in tmp_path.rglob("*") if p.is_file()]
        assert picture in files and any(p.name == "ledger.db" for p in files)
        if any(marker.encode() in path.read_bytes() for path in files):
            pytest.fail("Worker copied a private value into its state")
    finally:
        stop_workshops(service)
    out, err = capsys.readouterr()
    if marker in out + err:
        pytest.fail("Worker printed its credential")
    assert (out, err) == ("", "stale state removed: 0\n")


@pytest.mark.parametrize("existing", ["stale", "symlink"])
def test_worker_replaces_socket_path(tmp_path, monkeypatch, existing):
    from services.worker import __main__ as worker

    monkeypatch.chdir(tmp_path)
    path = Path("worker.sock")
    target = Path("target")
    if existing == "stale":
        with socket.socket(socket.AF_UNIX) as stale:
            stale.bind(str(path))
        assert path.is_socket()
    else:
        target.write_bytes(b"untouched")
        target.chmod(0o600)
        path.symlink_to(target)
    monkeypatch.setenv("SAY_UNCHEESE_WORKER_SOCKET", str(path))
    monkeypatch.setenv("SAY_UNCHEESE_API_UID", "42")

    def serve(server):
        assert path.is_socket() and not path.is_symlink()
        # A connect succeeds only on a listening socket (SO_ACCEPTCONN is Linux-only for AF_UNIX).
        with socket.socket(socket.AF_UNIX) as client:
            client.connect(str(path))

    with (
        patch.object(worker, "build_service"),
        patch.object(worker.signal, "signal"),
        patch.object(worker.WorkerServer, "serve_forever", serve),
        patch("services.worker.runtime.stop_workshops"),
    ):
        worker.main()
    assert not os.path.lexists(path)
    if existing == "symlink":
        assert target.read_bytes() == b"untouched"
        assert target.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("existing", ["absent", "stale", "symlink"])
def test_worker_sets_socket_mode_and_cleans_up(tmp_path, monkeypatch, existing):
    from services.worker import __main__ as worker

    path = tmp_path / "worker.sock"
    if existing == "stale":
        path.touch()
        monkeypatch.setattr(Path, "is_socket", lambda self: self == path)
    elif existing == "symlink":
        path.symlink_to(tmp_path / "missing")

    def bind():
        assert not os.path.lexists(path)
        path.touch()

    monkeypatch.setenv("SAY_UNCHEESE_WORKER_SOCKET", str(path))
    monkeypatch.setenv("SAY_UNCHEESE_API_UID", "42")
    with (
        patch.object(worker, "WorkerServer") as factory,
        patch.object(worker, "build_service") as build,
        patch.object(worker.signal, "signal"),
        patch("services.worker.runtime.stop_workshops") as stop,
    ):
        server = factory.return_value.__enter__.return_value
        server.server_bind.side_effect = bind
        modes = []
        server.serve_forever.side_effect = lambda: modes.append(path.stat().st_mode & 0o777)
        worker.main()
        factory.assert_called_once_with(str(path), build.return_value, 42, bind_and_activate=False)
        assert modes == [0o660]
        assert not path.exists()
        stop.assert_called_once_with(build.return_value)


@pytest.mark.parametrize("join_error", [None, RuntimeError("join failed")])
def test_close_error_still_waits_for_cleanup(join_error):
    from unittest.mock import Mock

    from services.worker.runtime import stop_workshops

    service = Mock()
    error = ExceptionGroup("close", [OSError("retire")])
    service.close.side_effect = error
    service._cleaner.join.side_effect = join_error
    with pytest.raises(ExceptionGroup) as caught:
        stop_workshops(service)
    assert caught.value is error
    service._cleaner.join.assert_called_once_with(timeout=1800)
