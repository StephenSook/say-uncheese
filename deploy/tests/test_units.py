"""Check both services and rehearse the origin install without root or systemd."""

import configparser
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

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
    # Only the picture origin is paced, so a take-back can land while a download is open.
    # The env file may override the defaults (systemd applies EnvironmentFile after Environment).
    pacing = (
        " --delay ${PICTURE_DELAY} --chunk-size ${PICTURE_CHUNK_SIZE}" if kind == "picture" else ""
    )
    assert shlex.split(service["ExecStart"]) == shlex.split(
        f"/usr/bin/python3 -B -m services.{kind} serve "
        f"--root {state} --host 127.0.0.1 --port {KINDS[kind]}{pacing}"
    )
    if kind == "picture":
        assert shlex.split(service["Environment"]) == [
            "PICTURE_DELAY=0.5",
            "PICTURE_CHUNK_SIZE=2048",
        ]
    else:
        assert "Environment" not in service
    assert unit["Install"]["WantedBy"] == "multi-user.target"


def test_picture_pacing_defaults_reach_the_origin(tmp_path):
    """The unit's default pacing values parse and slow a 60 KB drawing to at least 10 s."""
    from services.picture.server import PictureApp

    unit = configparser.ConfigParser(interpolation=None)
    unit.optionxform = str
    unit.read_string((DEPLOY / "systemd" / "say-uncheese-picture.service").read_text())
    env = dict(item.split("=", 1) for item in shlex.split(unit["Service"]["Environment"]))
    app = PictureApp(
        tmp_path, delay=float(env["PICTURE_DELAY"]), chunk_size=int(env["PICTURE_CHUNK_SIZE"])
    )
    chunks = -(-60_000 // app.chunk_size)
    assert (chunks - 1) * app.delay >= 10


def test_paced_download_fits_inside_the_card_worker_deadline():
    """A 120 KB drawing must finish well inside the worker's one-exchange deadline, or the
    no-push control arm would be cut by the worker instead of finishing in full."""
    unit = configparser.ConfigParser(interpolation=None)
    unit.optionxform = str
    unit.read_string((DEPLOY / "systemd" / "say-uncheese-picture.service").read_text())
    env = dict(item.split("=", 1) for item in shlex.split(unit["Service"]["Environment"]))
    delay, chunk = float(env["PICTURE_DELAY"]), int(env["PICTURE_CHUNK_SIZE"])
    dockerfile = (DEPLOY.parent / "sandbox" / "Dockerfile").read_text()
    deadlines = {int(x) for x in re.findall(r'ARG TIMEOUT_SECONDS="(\d+)"', dockerfile)}
    assert len(deadlines) == 1, deadlines
    (deadline,) = deadlines
    assert (-(-120_000 // chunk) - 1) * delay + 10 <= deadline


@pytest.fixture
def provision(tmp_path):
    script = (DEPLOY / "provision.sh").read_text()
    assert "# Asset origins" in script
    block = script.split("# Asset origins", 1)[1].split("\n", 1)[1].split("# Caddy: TLS")[0]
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
