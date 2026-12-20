"""Check both services and rehearse the origin install without root or systemd."""

import configparser
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from services.broker.openclaw_profile import DEFAULT_PROXY_PORT

DEPLOY = Path(__file__).resolve().parents[1]
PREFIX = "/opt/say-uncheese"
KINDS = {"picture": 8090, "background": 8092}


@pytest.mark.parametrize("kind", KINDS)
def test_service(kind):
    unit = configparser.ConfigParser(interpolation=None)
    unit.optionxform = str
    unit.read_string((DEPLOY / "systemd" / f"say-uncheese-{kind}.service").read_text())
    service = unit["Service"]
    state = f"{PREFIX}/state/{kind}"
    expected = {
        "User": f"uncheese-{kind}",
        "WorkingDirectory": f"{PREFIX}/app",
        "EnvironmentFile": f"/etc/say-uncheese/{kind}.env",
        "NoNewPrivileges": "yes",
        "ProtectSystem": "strict",
        "ProtectHome": "yes",
        "PrivateTmp": "yes",
        "PrivateDevices": "yes",
        "ReadWritePaths": state,
        "RestrictAddressFamilies": "AF_INET AF_INET6 AF_UNIX",
        "CapabilityBoundingSet": "",
        "SystemCallFilter": "@system-service",
        "MemoryMax": "256M",
        "TasksMax": "128",
        "LimitNOFILE": "1024",
        "SystemCallArchitectures": "native",
        "UMask": "0077",
        "ProtectKernelTunables": "yes",
        "ProtectKernelModules": "yes",
        "ProtectControlGroups": "yes",
        "RestrictNamespaces": "yes",
        "LockPersonality": "yes",
        "RestrictSUIDSGID": "yes",
        "ProtectProc": "invisible",
        "ProcSubset": "pid",
        "RestrictRealtime": "yes",
        "Restart": "on-failure",
    }
    assert {name: service.get(name) for name in expected} == expected
    # Both origins are paced: a take-back can land while the picture download is open, and
    # the background download (another host) is the control that must keep running.
    # The env file may override the defaults (systemd applies EnvironmentFile after Environment).
    var = kind.upper()
    # Only the picture can be taken back, so only its origin holds open downloads.
    hold = " --hold-seconds ${PICTURE_HOLD_SECONDS}" if kind == "picture" else ""
    assert shlex.split(service["ExecStart"]) == shlex.split(
        f"/usr/bin/python3 -B -m services.{kind} serve "
        f"--root {state} --host 127.0.0.1 --port {KINDS[kind]}"
        f" --delay ${{{var}_DELAY}} --chunk-size ${{{var}_CHUNK_SIZE}}"
        f" --max-transfer-seconds ${{{var}_MAX_TRANSFER_SECONDS}}{hold}"
    )
    assert shlex.split(service["Environment"]) == [
        f"{var}_DELAY=0.5",
        f"{var}_CHUNK_SIZE=2048",
        f"{var}_MAX_TRANSFER_SECONDS=20",
        *(["PICTURE_HOLD_SECONDS=15"] if hold else []),
    ]
    assert unit["Install"]["WantedBy"] == "multi-user.target"


def test_paced_download_fits_inside_the_card_worker_deadline(tmp_path, monkeypatch):
    """Check the real pauses without waiting for the downloads."""
    from services.picture.server import PictureApp
    from tests.picture.wsgi import ASSET, SECOND, request

    unit = configparser.ConfigParser(interpolation=None)
    unit.optionxform = str
    unit.read_string((DEPLOY / "systemd" / "say-uncheese-picture.service").read_text())
    env = dict(item.split("=", 1) for item in shlex.split(unit["Service"]["Environment"]))
    app = PictureApp(
        tmp_path,
        delay=float(env["PICTURE_DELAY"]),
        chunk_size=int(env["PICTURE_CHUNK_SIZE"]),
        max_transfer_seconds=float(env["PICTURE_MAX_TRANSFER_SECONDS"]),
    )
    dockerfile = (DEPLOY.parent / "sandbox" / "Dockerfile").read_text()
    (deadline,) = re.findall(r'ARG TIMEOUT_SECONDS="(\d+)"', dockerfile)
    (limit,) = re.findall(r'ARG MAX_PICTURE_BYTES="(\d+)"', dockerfile)
    assert app.max_bytes == int(limit) == 10 * 1024 * 1024

    def pacing(asset, size):
        pauses = []
        monkeypatch.setattr("time.sleep", pauses.append)
        app.put(asset, bytes(size))
        chunks = request(app, f"/p/{asset}", helper="elf")
        assert len(pauses) == len(chunks) - 1 > 0
        assert sum(map(len, chunks)) == size
        return sum(pauses)

    assert pacing(ASSET, 60_000) >= 10
    # A take-back adds the hold once. A worker that gave up first would hide who cut the line.
    hold = float(env["PICTURE_HOLD_SECONDS"])
    assert pacing(SECOND, app.max_bytes) + hold + 10 <= int(deadline)
    # A sandbox asks for its policy every 10 s. The slowest load measured on the live site
    # came 11.2 s after the take-back.
    assert hold >= 11.2 + 3


def test_the_card_intake_waits_longer_than_the_worker_may_take():
    """The worker opens the hand-in connection before the picture connection, the plan and the
    download. If the intake hung up first, a finished download could not become a card."""
    from services.card_intake.server import IntakeApp

    sandbox = DEPLOY.parent / "sandbox"
    (limit,) = re.findall(r'ARG TIMEOUT_SECONDS="(\d+)"', (sandbox / "Dockerfile").read_text())
    (plan,) = re.findall(
        r"const PLAN_TIMEOUT: Duration = Duration::from_secs\((\d+)\)",
        (sandbox / "card-worker/src/lib.rs").read_text(),
    )
    connect = download = int(limit)
    assert IntakeApp("unused").request_wait >= connect + int(plan) + download + 10


@pytest.fixture
def provision(tmp_path):
    script = (DEPLOY / "provision.sh").read_text()
    assert "# Asset origins" in script
    block = script.split("# Asset origins", 1)[1].split("\n", 1)[1].split("# Workshop services")[0]
    block = block.replace("/etc/", "./etc/")
    (tmp_path / "etc/systemd/system").mkdir(parents=True)
    stubs = """
set -eu
PREFIX=$PWD/prefix
SVC_USER=uncheese
id() { return 1; }
useradd() { echo "$*" >> users; }
systemctl() { echo "$*" >> units; }
sleep() { echo "sleep $*" >> probes; }
python3() {
  if [ "$1" != -I ]; then command python3 "$@"; return; fi
  [[ "$*" == *urllib* ]] || exit 2
  local url="${!#}"
  echo "$url" >> probes
  [[ "$url" != "$down" ]]
}
chown() { echo "$*" >> owners; }
install() {
  echo "$*" >> installs
  local args=()
  while [ "$#" -gt 0 ]; do
    case "$1" in
      -o|-g) shift 2 ;;
      *) args+=("$1"); shift ;;
    esac
  done
  command install "${args[@]}"
}
"""
    env = {
        "PATH": f"{Path(sys.executable).parent}:{os.environ['PATH']}",
        "root": str(DEPLOY.parent),
    }

    def run(down=""):
        return subprocess.run(
            ["bash", "-c", stubs + block], cwd=tmp_path, env={**env, "down": down}
        )

    return run


def test_restart_twice(tmp_path, provision):
    for _ in range(2):
        (tmp_path / "units").write_text("")
        assert provision().returncode == 0
        units = (tmp_path / "units").read_text().splitlines()
        assert units[0] == "daemon-reload"
        for kind in KINDS:
            restart = f"restart say-uncheese-{kind}.service"
            assert units.count(restart) == 1


def test_refuse_linked_state(tmp_path, provision):
    state = tmp_path / "prefix/state/picture"
    state.mkdir(parents=True)
    (state / "picture").symlink_to(tmp_path)
    assert provision().returncode != 0


@pytest.mark.parametrize("kind", KINDS)
def test_health_timeout(tmp_path, provision, kind):
    url = f"http://127.0.0.1:{KINDS[kind]}/health"
    assert provision(url).returncode != 0
    probes = (tmp_path / "probes").read_text().splitlines()
    assert probes[probes.index(url) :] == [url, "sleep 1"] * 19 + [url]


def test_install_twice(tmp_path, provision):
    snapshots = {}
    for _ in range(2):
        assert provision().returncode == 0
        units = (tmp_path / "units").read_text()
        assert "daemon-reload" in units
        for kind in KINDS:
            user = f"uncheese-{kind}"
            users = (tmp_path / "users").read_text()
            assert any(
                line.endswith(user)
                and all(
                    flag in line.split()
                    for flag in ("--system", "--no-create-home", "/usr/sbin/nologin")
                )
                for line in users.splitlines()
            )
            state = tmp_path / "prefix/state" / kind
            installs = (tmp_path / "installs").read_text().splitlines()
            for directory in (state, state / kind):
                assert directory.stat().st_mode & 0o777 == 0o700
                assert f"-d -o {user} -g {user} -m 0700 {directory}" in installs
            unit = f"say-uncheese-{kind}.service"
            assert (tmp_path / "etc/systemd/system" / unit).read_bytes() == (
                DEPLOY / "systemd" / unit
            ).read_bytes()
            assert f"enable {unit}" in units
            for source in (DEPLOY.parent / "services" / kind).glob("*.py"):
                code = tmp_path / "prefix/app/services" / kind / source.name
                assert code.read_bytes() == source.read_bytes()
                assert not code.stat().st_mode & 0o022
            config = tmp_path / f"etc/say-uncheese/{kind}.env"
            assert f"root:root ./etc/say-uncheese/{kind}.env" in (tmp_path / "owners").read_text()
            assert config.stat().st_mode & 0o777 == 0o600
            name, _, value = config.read_text().strip().partition("=")
            assert name == f"{kind.upper()}_ADMIN_TOKEN"
            assert len(value) == 64
            identity = (config.stat().st_ino, config.stat().st_mtime_ns)
            assert snapshots.setdefault(kind, identity) == identity


def unit_ports(text):
    """Every --port value of a unit, however its ExecStart line quotes or spaces it."""
    words = shlex.split(text.replace("\\\n", " "), comments=True)
    pairs = [*zip(words, words[1:], strict=False), *(w.split("=", 1) for w in words if "=" in w)]
    return {int(value) for name, value in pairs if name == "--port"}


@pytest.mark.parametrize("flag", ["--port 8093", "--port=8093", '--port "8093"', "--port  8093"])
def test_unit_ports_reads_every_spelling(flag):
    assert unit_ports(f"[Service]\nExecStart=/bin/x \\\n  {flag} --other 1\n") == {8093}


def test_worker_default_ports_are_free_on_the_server():
    # CS03 on beb3b83: the model proxy default was 8092, which the background origin
    # holds on the VM, so every live workshop failed at boot with EADDRINUSE.
    units = [unit.read_text() for unit in (DEPLOY / "systemd").glob("*.service")]
    taken = set().union(*map(unit_ports, units))
    assert {8090, 8092} <= taken
    caddy = (DEPLOY / "Caddyfile.tmpl").read_text()
    proxied = {int(p) for p in re.findall(r"127\.0\.0\.1:(\d+)", caddy)}
    assert {8080, 8090, 8092} <= proxied
    taken |= proxied
    live = (DEPLOY.parent / "services/workshop/live.py").read_text()
    local = r"127\.0\.0\.1:(\d+)"
    intake = re.search(rf'"SAY_UNCHEESE_INTAKE_BIND", "{local}"', live)
    gateway = re.search(rf'"SAY_UNCHEESE_GATEWAY_ENDPOINT", "https://{local}"', live)
    defaults = [DEFAULT_PROXY_PORT, int(intake[1]), int(gateway[1])]
    assert len(set(defaults)) == 3
    assert not taken & set(defaults)
