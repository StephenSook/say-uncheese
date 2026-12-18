"""Check both services and rehearse the origin install without root or systemd."""

import configparser
import os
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
        "Restart": "on-failure",
    }
    for name, value in expected.items():
        assert service[name] == value
    assert shlex.split(service["ExecStart"]) == shlex.split(
        f"/usr/bin/python3 -B -m services.{kind} serve "
        f"--root {state} --host 127.0.0.1 --port {KINDS[kind]}"
    )
    assert unit["Install"]["WantedBy"] == "multi-user.target"


def test_install_twice(tmp_path):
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
    snapshots = {}
    for _ in range(2):
        subprocess.run(["bash", "-c", stubs + block], cwd=tmp_path, env=env, check=True)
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
            assert state.stat().st_mode & 0o777 == 0o700
            assert f"-o {user} -g {user} -m 0700 {state}" in (tmp_path / "installs").read_text()
            unit = f"say-uncheese-{kind}.service"
            assert (tmp_path / "etc/systemd/system" / unit).read_bytes() == (
                DEPLOY / "systemd" / unit
            ).read_bytes()
            assert f"enable --now {unit}" in units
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
