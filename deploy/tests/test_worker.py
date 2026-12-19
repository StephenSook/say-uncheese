"""Verify the private worker layout without root or service processes."""

import subprocess
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[1]
SOCKET = "/run/say-uncheese/worker.sock"


def unit(name):
    return (DEPLOY / "systemd" / f"say-uncheese-{name}.service").read_text().splitlines()


@pytest.mark.parametrize("name,user", [("worker", "uncheese-gw"), ("api", "uncheese-api")])
def test_workshop_units(name, user):
    lines = unit(name)
    for row in (
        f"User={user}",
        f"Group={user}",
        "WorkingDirectory=/opt/say-uncheese/app",
        f"ExecStart=/opt/say-uncheese/venv/bin/python -B -m services.{name}",
        f"Environment=SAY_UNCHEESE_WORKER_SOCKET={SOCKET}",
        "Environment=SAY_UNCHEESE_ENVIRONMENT=live",
        "NoNewPrivileges=yes",
        "CapabilityBoundingSet=",
        "ProtectSystem=strict",
        "ProtectHome=yes",
        "UMask=0077",
    ):
        assert row in lines
    credentials = [line for line in lines if line.startswith("LoadCredential=")]
    if name == "worker":
        assert "SupplementaryGroups=docker" in lines
        assert "RuntimeDirectory=say-uncheese" in lines
        assert "RuntimeDirectoryMode=0750" in lines
        assert any("chgrp -h uncheese-rpc /run/say-uncheese " + SOCKET in row for row in lines)
        assert "EnvironmentFile=/etc/say-uncheese/worker.env" in lines
        assert sorted(credentials) == [
            "LoadCredential=picture.env:/etc/say-uncheese/picture.env",
            "LoadCredential=requesty-api-key:/etc/say-uncheese/credentials/requesty-api-key",
        ]
    else:
        assert "SupplementaryGroups=uncheese-rpc" in lines
        assert "Requires=say-uncheese-worker.service" in lines
        assert "After=say-uncheese-worker.service" in lines
        assert credentials == [
            "LoadCredential=session-key:/etc/say-uncheese/credentials/session-key"
        ]
        assert not any("requesty" in row.lower() for row in lines)
        assert [row for row in lines if "docker" in row.lower()] == [
            "InaccessiblePaths=-/run/docker.sock -/run/containerd -/opt/say-uncheese/state"
        ]
        assert "EnvironmentFile=/etc/say-uncheese/api.env" in lines
        for line in unit("picture"):
            if line.startswith(("Protect", "Private", "Restrict", "SystemCall", "Lock", "Proc")):
                assert line in lines


def test_rpc_membership_and_check_rows():
    source = (DEPLOY / "provision.sh").read_text()
    assert "groupadd --system uncheese-rpc" in source
    assert 'gpasswd -M "$API_USER" uncheese-rpc' in source
    check = (DEPLOY / "check_worker.sh").read_text()
    assert 'check "api user NOT in docker group"' in check
    rows = check.split('check "docker active"')[1]
    for expected in [
        SOCKET,
        "uncheese-gw:uncheese-rpc 660",
        "getent group uncheese-rpc",
        "uncheese-api",
        "systemctl is-active --quiet say-uncheese-worker.service",
        "systemctl is-active --quiet say-uncheese-api.service",
        "/etc/say-uncheese/credentials",
        "requesty-api-key",
        "session-key",
        "root:root 600",
    ]:
        assert expected in rows


def test_provision_credentials_and_units(tmp_path):
    source = (DEPLOY / "provision.sh").read_text()
    block = source.split("# Workshop services\n")[1].split("# Caddy: TLS")[0]
    config = tmp_path / "etc/say-uncheese"
    (tmp_path / "etc/systemd/system").mkdir(parents=True)
    (tmp_path / "state/picture/picture").mkdir(parents=True)
    config.mkdir()
    plugin = tmp_path / "openclaw/lib/node_modules/openclaw/dist/extensions/openshell"
    plugin.mkdir(parents=True)
    (plugin / "package.json").write_text("{}")
    stubs = r"""
set -eu
PREFIX=$PWD
API_USER=uncheese-api
GW_USER=uncheese-gw
VM_HOST=worker.invalid
SU_RELEASE_DIR=release
app=$PREFIX/app
sudo() { echo "$*" >> build; }
id() { echo 123; }
chown() { echo "$*" >> owners; }
systemctl() { echo "$*" >> units; }
setfacl() { echo "$*" >> acl; }
openssl() {
    [[ "$1 $2" = "rand -out" && "$4" = 48 ]]
    echo called >> random
    dd if=/dev/zero of="$3" bs=48 count=1 2>/dev/null
}
install() {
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
    script = stubs + block.replace("/etc/", "./etc/")
    for _ in range(2):
        subprocess.run(
            ["bash", "-c", script], cwd=tmp_path, env={"root": str(DEPLOY.parent)}, check=True
        )
        credentials = config / "credentials"
        assert credentials.stat().st_mode & 0o777 == 0o700
        assert not (credentials / "requesty-api-key").exists()
        session = credentials / "session-key"
        assert session.stat().st_mode & 0o777 == 0o600
        assert session.stat().st_size == 48
        assert (tmp_path / "random").read_text().splitlines() == ["called"]
        for kind, group in [("worker", "uncheese-gw"), ("api", "uncheese-api")]:
            env = config / f"{kind}.env"
            assert env.stat().st_mode & 0o777 == 0o640
            assert (
                f"root:{group} ./etc/say-uncheese/{kind}.env" in (tmp_path / "owners").read_text()
            )
            name = f"say-uncheese-{kind}.service"
            assert (tmp_path / "etc/systemd/system" / name).read_text().splitlines() == unit(kind)
        worker = (config / "worker.env").read_text()
        assert "SAY_UNCHEESE_API_UID=123" in worker
        assert "SAY_UNCHEESE_PICTURE_HOST=pictures.worker.invalid" in worker
        assert "SAY_UNCHEESE_MODEL_ROUTE=requesty" in worker
        assert "REQUESTY_API_KEY" not in worker + (config / "api.env").read_text()
        assert "u:uncheese-gw:rwx" in (tmp_path / "acl").read_text()
        assert (tmp_path / "extensions/openshell/package.json").is_file()
        build = (tmp_path / "build").read_text().splitlines()[-1]
        assert build.startswith("-u uncheese-gw docker build -t say-uncheese-sandbox:live ")
        assert "--build-arg PICTURE_HOST=pictures.worker.invalid" in build
        assert build.endswith("/app/sandbox")
