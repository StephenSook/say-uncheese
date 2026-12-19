"""Verify the private worker layout without root or service processes."""

import re
import subprocess
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[1]
SOCKET = "/run/say-uncheese/worker.sock"


def unit(name):
    return (DEPLOY / "systemd" / f"say-uncheese-{name}.service").read_text().splitlines()


PLUGIN = "@openclaw/openshell-sandbox"
# Stands in for npm: `pack` writes a tarball of a minimal plugin into the destination and
# prints the JSON npm prints; `install` creates one dependency. Each call goes to npm-calls.
NPM_STUB = r"""
npm() {
    echo "$*" >> "$PREFIX/npm-calls"
    case "$1" in
        pack)
            local dest=$4
            mkdir -p "$dest/fixture/package/dist"
            printf '{"name":"%s","version":"%s"}\n' "$FAKE_NAME" "$FAKE_VERSION" \
                > "$dest/fixture/package/package.json"
            echo 'export {}' > "$dest/fixture/package/dist/index.js"
            tar -czf "$dest/plugin.tgz" -C "$dest/fixture" package
            printf '[{"filename":"plugin.tgz","integrity":"%s"}]\n' "$FAKE_INTEGRITY"
            ;;
        install) mkdir -p node_modules/zod ;;
    esac
}
"""
TEST_PATH = "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin"


def provision_pin(name):
    source = (DEPLOY / "provision.sh").read_text()
    found = re.findall(rf'^{name}="([^"]+)"$', source, re.M)
    assert len(found) == 1, name
    return found[0]


def plugin_block():
    source = (DEPLOY / "provision.sh").read_text()
    marker = "# Pinned OpenShell plugin."
    return marker + source.split(marker)[1].split("systemctl start docker")[0]


def run_plugin_block(tmp_path, integrity, name=PLUGIN, version=None):
    script = "set -euo pipefail\nPREFIX=$PWD\n" + NPM_STUB + plugin_block()
    env = {
        "PATH": TEST_PATH,
        "FAKE_NAME": name,
        "FAKE_VERSION": version or provision_pin("OPENSHELL_PLUGIN_VERSION"),
        "FAKE_INTEGRITY": integrity,
    }
    return subprocess.run(
        ["bash", "-c", script.replace("install -d -o root -g root", "install -d")],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    )


def test_plugin_pin_tracks_openclaw():
    assert provision_pin("OPENSHELL_PLUGIN") == PLUGIN
    assert provision_pin("OPENSHELL_PLUGIN_VERSION") == provision_pin("OPENCLAW_VERSION")
    assert re.fullmatch(r"sha512-[A-Za-z0-9+/]{86}==", provision_pin("OPENSHELL_PLUGIN_INTEGRITY"))


def test_plugin_installs_once_from_the_pinned_tarball(tmp_path):
    integrity = provision_pin("OPENSHELL_PLUGIN_INTEGRITY")
    for _ in range(2):
        result = run_plugin_block(tmp_path, integrity)
        assert result.returncode == 0, result.stderr
    plugin = tmp_path / "extensions/openshell"
    version = provision_pin("OPENSHELL_PLUGIN_VERSION")
    assert (plugin / ".pin").read_text() == f"{PLUGIN}@{version} {integrity}\n"
    assert (plugin / "dist/index.js").is_file()
    peer = plugin / "node_modules/openclaw"
    assert peer.is_symlink()
    assert str(peer.readlink()) == f"{tmp_path}/openclaw/lib/node_modules/openclaw"
    calls = (tmp_path / "npm-calls").read_text().splitlines()
    assert len(calls) == 2
    assert calls[0].startswith("pack --json --pack-destination ")
    assert calls[0].endswith(f" {PLUGIN}@{version}")
    assert calls[1] == "install --omit=dev --legacy-peer-deps --ignore-scripts --no-audit --no-fund"
    assert not list((tmp_path / "extensions").glob(".openshell.*"))


@pytest.mark.parametrize("case", ["integrity", "name", "version"])
def test_plugin_refuses_a_tarball_that_is_not_the_pin(tmp_path, case):
    old = tmp_path / "extensions/openshell"
    old.mkdir(parents=True)
    (old / ".pin").write_text("old pin\n")
    integrity = provision_pin("OPENSHELL_PLUGIN_INTEGRITY")
    result = run_plugin_block(
        tmp_path,
        "sha512-" + "A" * 86 + "==" if case == "integrity" else integrity,
        name="@openclaw/other" if case == "name" else PLUGIN,
        version="2026.12.15" if case == "version" else None,
    )
    assert result.returncode != 0
    assert "OpenShell plugin" in result.stderr
    assert (old / ".pin").read_text() == "old pin\n"
    assert not list((tmp_path / "extensions").glob(".openshell.*"))


def test_plugin_replaces_an_older_install(tmp_path):
    old = tmp_path / "extensions/openshell"
    old.mkdir(parents=True)
    (old / ".pin").write_text("old pin\n")
    (old / "stale.js").write_text("")
    result = run_plugin_block(tmp_path, provision_pin("OPENSHELL_PLUGIN_INTEGRITY"))
    assert result.returncode == 0, result.stderr
    assert not (old / "stale.js").exists()
    assert (old / ".pin").read_text().startswith(PLUGIN + "@")
    assert not list((tmp_path / "extensions").glob(".openshell.*"))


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
    stubs = (
        r"""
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
        + NPM_STUB
    )
    script = stubs + block.replace("/etc/", "./etc/")
    run_env = {
        "root": str(DEPLOY.parent),
        "PATH": TEST_PATH,
        "FAKE_NAME": PLUGIN,
        "FAKE_VERSION": provision_pin("OPENSHELL_PLUGIN_VERSION"),
        "FAKE_INTEGRITY": provision_pin("OPENSHELL_PLUGIN_INTEGRITY"),
    }
    for _ in range(2):
        subprocess.run(["bash", "-c", script], cwd=tmp_path, env=run_env, check=True)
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
        assert len((tmp_path / "npm-calls").read_text().splitlines()) == 2
        build = (tmp_path / "build").read_text().splitlines()[-1]
        assert build.startswith("-u uncheese-gw docker build -t say-uncheese-sandbox:live ")
        assert "--build-arg PICTURE_HOST=pictures.worker.invalid" in build
        assert build.endswith("/app/sandbox")
