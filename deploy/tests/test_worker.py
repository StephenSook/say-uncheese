"""Verify the private worker layout without root or service processes."""

import importlib.util
import io
import json
import re
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[1]
SOCKET = "/run/say-uncheese/worker.sock"
_spec = importlib.util.spec_from_file_location("plugin_tree", DEPLOY / "plugin_tree.py")
plugin_tree = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(plugin_tree)


def unit(name):
    return (DEPLOY / "systemd" / f"say-uncheese-{name}.service").read_text().splitlines()


def test_standalone_worker_includes_clean_renderer():
    source = (DEPLOY / "provision.sh").read_text()
    standalone = source.split("# Standalone provisioning")[1].split("fi\n")[0]
    assert "web/public/card-core.wasm" in standalone


PLUGIN = "@openclaw/openshell-sandbox"
TEST_PATH = "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin"
# Stands in for curl: copies $FIXTURE to the -o path and logs each call to curl-calls.
CURL_STUB = r"""
curl() {
    echo "$*" >> "$PREFIX/curl-calls"
    local out=
    while [ "$#" -gt 0 ]; do
        if [ "$1" = -o ]; then out=$2; shift; fi
        shift
    done
    cp "$FIXTURE" "$out"
}
"""


def provision_pin(name):
    source = (DEPLOY / "provision.sh").read_text()
    found = re.findall(rf'^{name}="([^"]+)"$', source, re.M)
    assert len(found) == 1, name
    return found[0]


def make_tarball(path, name=PLUGIN, version=None, extra=b""):
    """A deterministic plugin tarball with one bundled dependency; returns its sha512 SRI."""
    version = version or provision_pin("OPENSHELL_PLUGIN_VERSION")
    files = {
        "package/package.json": json.dumps({"name": name, "version": version}).encode(),
        "package/dist/index.js": b"export {}\n" + extra,
        "package/node_modules/zod/package.json": b'{"name":"zod","version":"4.6.7"}',
    }
    with tarfile.open(path, "w:gz") as tar:
        for member, body in files.items():
            info = tarfile.TarInfo(member)
            info.size, info.mtime, info.mode = len(body), 0, 0o644
            tar.addfile(info, io.BytesIO(body))
    return plugin_tree.sri(path)


def with_pin(block, integrity):
    line = 'OPENSHELL_PLUGIN_INTEGRITY="{}"'
    pinned = line.format(provision_pin("OPENSHELL_PLUGIN_INTEGRITY"))
    assert block.count(pinned) == 1
    return block.replace(pinned, line.format(integrity))


def plugin_block():
    source = (DEPLOY / "provision.sh").read_text()
    marker = "# Pinned OpenShell plugin."
    return marker + source.split(marker)[1].split("systemctl start docker")[0]


def run_plugin_block(tmp_path, pin, fixture, stub=""):
    block = with_pin(plugin_block(), pin).replace("install -d -o root -g root", "install -d")
    script = "set -euo pipefail\nPREFIX=$PWD\n" + CURL_STUB + stub + block
    env = {"PATH": TEST_PATH, "root": str(DEPLOY.parent), "FIXTURE": str(fixture)}
    return subprocess.run(
        ["bash", "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True
    )


def installs(tmp_path):
    return sorted(path.name for path in (tmp_path / "plugins").glob("openshell-*"))


def linked(tmp_path):
    return (tmp_path / "extensions/openshell").resolve()


def leftovers(tmp_path):
    return list((tmp_path / "plugins").glob(".*"))


def test_plugin_pin_tracks_openclaw():
    version = provision_pin("OPENSHELL_PLUGIN_VERSION")
    assert provision_pin("OPENSHELL_PLUGIN") == PLUGIN
    assert version == provision_pin("OPENCLAW_VERSION")
    assert re.fullmatch(r"sha512-[A-Za-z0-9+/]{86}==", provision_pin("OPENSHELL_PLUGIN_INTEGRITY"))
    url = provision_pin("OPENSHELL_PLUGIN_URL")
    assert url == (
        "https://registry.npmjs.org/@openclaw/openshell-sandbox/-/"
        "openshell-sandbox-$OPENSHELL_PLUGIN_VERSION.tgz"
    )
    commands = [line for line in plugin_block().splitlines() if not line.lstrip().startswith("#")]
    assert not [line for line in commands if re.search(r"\bnpm\b", line)]


def test_tree_digest_sees_every_change(tmp_path):
    root = tmp_path / "copy"
    (root / "dist").mkdir(parents=True)
    (root / "dist/index.js").write_text("a")
    (root / "node_modules").mkdir()
    (root / "node_modules/openclaw").symlink_to("/opt/host")
    base = plugin_tree.tree(root)
    (root / ".tree").write_text("ignored")
    assert plugin_tree.tree(root) == base
    changes = [
        lambda: (root / "dist/index.js").write_text("b"),
        lambda: (root / "dist/index.js").chmod(0o755),
        lambda: (root / "dist/extra.js").write_text(""),
        lambda: (root / "node_modules/openclaw").unlink(),
    ]
    for change in changes:
        change()
        assert plugin_tree.tree(root) != base
    (root / "node_modules/openclaw").symlink_to("/opt/other")
    assert plugin_tree.tree(root) != base


def test_tree_digest_separates_names_from_bodies(tmp_path):
    first, second = tmp_path / "one", tmp_path / "two"
    for root, name in [(first, "ab"), (second, "a")]:
        root.mkdir()
        (root / name).write_text("c" if name == "ab" else "bc")
    assert plugin_tree.tree(first) != plugin_tree.tree(second)


def test_swap_replaces_a_link_and_keeps_a_real_folder(tmp_path):
    (tmp_path / "plugins/a").mkdir(parents=True)
    (tmp_path / "plugins/b").mkdir()
    link = tmp_path / "extensions/openshell"
    link.mkdir(parents=True)
    (link / "kept.js").write_text("")
    plugin_tree.swap(tmp_path / "plugins/a", link)
    assert link.resolve() == tmp_path / "plugins/a"
    aside = list((tmp_path / "plugins").glob("openshell-unmanaged-*"))
    assert len(aside) == 1 and (aside[0] / "kept.js").is_file()
    plugin_tree.swap(tmp_path / "plugins/b", link)
    assert link.resolve() == tmp_path / "plugins/b"
    assert not list((tmp_path / "plugins").glob(".link.*"))


def test_plugin_installs_once_from_the_pinned_tarball(tmp_path):
    fixture = tmp_path / "fixture.tgz"
    pin = make_tarball(fixture)
    for _ in range(2):
        result = run_plugin_block(tmp_path, pin, fixture)
        assert result.returncode == 0, result.stderr
    calls = (tmp_path / "curl-calls").read_text().splitlines()
    assert len(calls) == 1
    assert calls[0].startswith("-fsSL --proto =https -o ")
    assert calls[0].endswith("/openshell-sandbox-2026.12.14.tgz")
    [name] = installs(tmp_path)
    assert linked(tmp_path) == tmp_path / "plugins" / name
    copy = tmp_path / "plugins" / name
    host = f"{tmp_path}/openclaw/lib/node_modules/openclaw"
    assert (copy / ".pin").read_text() == f"{PLUGIN}@2026.12.14 {pin} {host}\n"
    assert (copy / ".tree").read_text().strip() == plugin_tree.tree(copy)
    assert (copy / "node_modules/zod/package.json").is_file()
    assert str((copy / "node_modules/openclaw").readlink()) == host
    assert not leftovers(tmp_path)


@pytest.mark.parametrize("case", ["bytes", "name", "version"])
def test_plugin_refuses_a_tarball_that_is_not_the_pin(tmp_path, case):
    good = tmp_path / "good.tgz"
    pin = make_tarball(good)
    assert run_plugin_block(tmp_path, pin, good).returncode == 0
    [old] = installs(tmp_path)
    (tmp_path / "plugins" / old / "dist/index.js").write_text("damaged")
    bad = tmp_path / "bad.tgz"
    if case == "bytes":
        make_tarball(bad, extra=b"// changed")
    else:
        bad_pin = make_tarball(
            bad,
            name="@openclaw/other" if case == "name" else PLUGIN,
            version="2026.12.15" if case == "version" else None,
        )
        pin = bad_pin
    result = run_plugin_block(tmp_path, pin, bad)
    assert result.returncode != 0
    assert "provision: OpenShell plugin " in result.stderr
    assert installs(tmp_path) == [old]
    assert linked(tmp_path) == tmp_path / "plugins" / old
    assert not leftovers(tmp_path)


def test_plugin_repairs_a_damaged_copy_with_a_matching_pin(tmp_path):
    fixture = tmp_path / "fixture.tgz"
    pin = make_tarball(fixture)
    assert run_plugin_block(tmp_path, pin, fixture).returncode == 0
    [old] = installs(tmp_path)
    (tmp_path / "plugins" / old / "dist/index.js").unlink()
    result = run_plugin_block(tmp_path, pin, fixture)
    assert result.returncode == 0, result.stderr
    assert len((tmp_path / "curl-calls").read_text().splitlines()) == 2
    new = [name for name in installs(tmp_path) if name != old]
    assert len(new) == 1
    assert linked(tmp_path) == tmp_path / "plugins" / new[0]
    assert (linked(tmp_path) / "dist/index.js").is_file()
    assert not leftovers(tmp_path)


def test_failed_switch_keeps_the_old_copy_linked(tmp_path):
    fixture = tmp_path / "fixture.tgz"
    pin = make_tarball(fixture)
    assert run_plugin_block(tmp_path, pin, fixture).returncode == 0
    [old] = installs(tmp_path)
    (tmp_path / "plugins" / old / ".pin").write_text("stale\n")
    # The switch itself is one rename (test_swap_...); here it fails as a whole.
    stub = 'python3() { if [ "$3" = swap ]; then return 1; fi; command python3 "$@"; }\n'
    result = run_plugin_block(tmp_path, pin, fixture, stub)
    assert result.returncode != 0
    assert "could not point" in result.stderr
    assert installs(tmp_path) == [old]
    assert linked(tmp_path) == tmp_path / "plugins" / old
    assert not leftovers(tmp_path)


def test_plugin_moves_an_unmanaged_folder_aside(tmp_path):
    fixture = tmp_path / "fixture.tgz"
    pin = make_tarball(fixture)
    manual = tmp_path / "extensions/openshell"
    manual.mkdir(parents=True)
    (manual / "manual.js").write_text("")
    result = run_plugin_block(tmp_path, pin, fixture)
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "extensions/openshell").is_symlink()
    [aside] = [name for name in installs(tmp_path) if name.startswith("openshell-unmanaged-")]
    assert (tmp_path / "plugins" / aside / "manual.js").is_file()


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


@pytest.fixture
def provision_workshop(tmp_path):
    source = (DEPLOY / "provision.sh").read_text()
    block = source.split("# Workshop services\n")[1]
    config = tmp_path / "etc/say-uncheese"
    (tmp_path / "etc/systemd/system").mkdir(parents=True)
    (tmp_path / "etc/caddy").mkdir()
    (tmp_path / "state/picture/picture").mkdir(parents=True)
    config.mkdir()
    stubs = (
        r"""
set -eu
umask 077
PREFIX=$PWD
API_USER=uncheese-api
GW_USER=uncheese-gw
VM_HOST=worker.invalid
SU_RELEASE_DIR=release
app=$PREFIX/app
sudo() { echo "$*" >> build; }
id() { echo 123; }
chown() { echo "$*" >> owners; }
caddy() {
    echo "caddy $1" >> units
    [ "$1" = validate ] && [ "$fail_caddy" != validate ]
}
mv() {
    command mv "$@"
    echo "mv $2" >> units
}
systemctl() {
    echo "$*" >> units
    if [ "$*" = "reload caddy" ] && [ "$fail_caddy" = reload ]; then return 1; fi
    if [ "$1" = daemon-reload ]; then
        file=./etc/systemd/system/say-uncheese-api.service.d/owner.conf
        if [ -f "$file" ]; then cat "$file" > at-reload; else : > at-reload; fi
    fi
}
stat() {
    [[ "$1 $2" = "-c %u:%a" && "$3" = ./etc/say-uncheese/credentials/owner-token.sha256 ]]
    python3 -I -B -c 'import os, sys
print("%s:%o" % (sys.argv[1], os.lstat(sys.argv[2]).st_mode & 0o7777))' "$owner_uid" "$3"
}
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
        + CURL_STUB
    )
    fixture = tmp_path / "fixture.tgz"
    # Redirect filesystem operations, keeping the absolute LoadCredential source in the unit.
    script = stubs + re.sub(r"(?<!:)/etc/", "./etc/", with_pin(block, make_tarball(fixture)))
    run_env = {
        "root": str(DEPLOY.parent),
        "PATH": f"{Path(sys.executable).parent}:{TEST_PATH}",
        "FIXTURE": str(fixture),
    }

    def run(uid=0, *, fail_caddy=""):
        result = subprocess.run(
            ["bash", "-c", script],
            cwd=tmp_path,
            env={**run_env, "owner_uid": str(uid), "fail_caddy": fail_caddy},
            capture_output=True,
            text=True,
        )
        assert (result.returncode != 0) == bool(fail_caddy), result.stderr
        return result.stderr.splitlines()

    return run


def test_provision_credentials_and_units(tmp_path, provision_workshop):
    config = tmp_path / "etc/say-uncheese"
    for _ in range(2):
        provision_workshop()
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
        routes = [s for s in worker.splitlines() if s.startswith("SAY_UNCHEESE_OWNER_ROUTES=")]
        assert routes == ["SAY_UNCHEESE_OWNER_ROUTES=requesty"]
        assert worker.splitlines().count("SAY_UNCHEESE_READY_ROOM=1") == 1
        assert worker.splitlines().count("SAY_UNCHEESE_READY_ROOM_SECONDS=21600") == 1
        assert "REQUESTY_API_KEY" not in worker + (config / "api.env").read_text()
        assert "u:uncheese-gw:rwx" in (tmp_path / "acl").read_text()
        assert (tmp_path / "extensions/openshell/package.json").is_file()
        assert len((tmp_path / "curl-calls").read_text().splitlines()) == 1
        build = (tmp_path / "build").read_text().splitlines()[-1]
        assert build.startswith("-u uncheese-gw docker build -t say-uncheese-sandbox:live ")
        assert "--build-arg PICTURE_HOST=pictures.worker.invalid" in build
        assert build.endswith("/app/sandbox")


OWNER_CONF = Path("etc/systemd/system/say-uncheese-api.service.d/owner.conf")
OWNER_DIGEST = Path("etc/say-uncheese/credentials/owner-token.sha256")


def test_owner_missing_digest_removes_stale_config(tmp_path, provision_workshop):
    conf = tmp_path / OWNER_CONF
    assert provision_workshop() == []
    assert not conf.parent.exists()
    assert "owner-token.sha256" not in (conf.parent.parent / "say-uncheese-api.service").read_text()
    conf.parent.mkdir()
    conf.write_text("old")
    assert provision_workshop() == []
    assert (tmp_path / "at-reload").read_bytes() == b""
    assert not conf.parent.exists()


@pytest.mark.parametrize("failure", ["validate", "reload"])
def test_owner_caddy_failure(tmp_path, provision_workshop, failure):
    digest = tmp_path / OWNER_DIGEST
    digest.parent.mkdir()
    digest.write_bytes(b"a" * 64)
    digest.chmod(0o600)
    live = tmp_path / "etc/caddy/Caddyfile"
    live.write_text("original")
    provision_workshop(fail_caddy=failure)
    calls = (tmp_path / "units").read_text().splitlines()
    assert ("caddy validate" if failure == "validate" else "reload caddy") in calls
    assert live.read_text() == "original"
    assert not (tmp_path / OWNER_CONF).exists()
    assert "daemon-reload" not in calls


@pytest.mark.parametrize("mode", [0o600, 0o000])
def test_owner_private_digest(tmp_path, provision_workshop, mode):
    digest = tmp_path / OWNER_DIGEST
    digest.parent.mkdir()
    digest.write_bytes(b"a" * 64)
    digest.chmod(mode)
    conf = tmp_path / OWNER_CONF
    expected = (
        b"[Service]\n"
        b"LoadCredential=owner-token.sha256:/etc/say-uncheese/credentials/owner-token.sha256\n"
        b"Environment=SAY_UNCHEESE_OWNER_TOKEN_FILE=%d/owner-token.sha256\n"
    )
    for _ in range(2):
        assert provision_workshop() == []
        calls = (tmp_path / "units").read_text().splitlines()
        swap = calls.index("mv ./etc/caddy/Caddyfile")
        write = calls.index(f"mv ./{OWNER_CONF}")
        assert calls.index("caddy validate") < swap < calls.index("reload caddy")
        assert calls.index("reload caddy") < write < calls.index("daemon-reload")
        assert (tmp_path / "at-reload").read_bytes() == conf.read_bytes() == expected
        assert conf.stat().st_mode & 0o7777 == 0o644
        assert f"root:root ./{OWNER_CONF}" in (tmp_path / "owners").read_text().splitlines()


@pytest.mark.parametrize(
    ("kind", "mode", "uid", "reason"),
    [
        ("link", 0o600, 0, "symlink"),
        ("directory", 0o700, 0, "regular file"),
        ("file", 0o600, 123, "root"),
        ("file", 0o640, 0, "mode"),
        ("file", 0o604, 0, "mode"),
        ("file", 0o620, 0, "mode"),
        ("file", 0o601, 0, "mode"),
    ],
)
def test_owner_invalid_digest(tmp_path, provision_workshop, kind, mode, uid, reason):
    digest = tmp_path / OWNER_DIGEST
    digest.parent.mkdir()
    if kind == "directory":
        digest.mkdir()
    elif kind == "link":
        target = tmp_path / "target"
        target.write_bytes(b"a" * 64)
        digest.symlink_to(target)
    else:
        digest.write_bytes(b"a" * 64)
    digest.chmod(mode)
    conf = tmp_path / OWNER_CONF
    conf.parent.mkdir()
    conf.write_text("old")
    other = conf.with_name("other.conf")
    other.write_text("keep")
    warnings = provision_workshop(uid)
    assert len(warnings) == 1
    assert digest.name in warnings[0] and reason in warnings[0]
    assert (tmp_path / "at-reload").read_bytes() == b""
    assert not conf.exists()
    assert other.read_text() == "keep"


def test_owner_provisioning_docs():
    photos = (DEPLOY.parent / "docs/API.md").read_text().split("## Owner photos")[1]
    step2, rest = photos.split("\n2. ", 1)[1].split("\n3. ", 1)
    step3 = rest.split("\n4. ", 1)[0]
    for name in ("deploy/provision.sh", "owner.conf", "owner-token.sha256"):
        assert name in step2
    assert "SAY_UNCHEESE_OWNER_ROUTES=requesty" in step3 and "worker.env" in step3
    off = rest.split("To turn off owner mode", 1)[1].split("\n\n", 1)[0]
    assert off.index("owner.conf") < off.index("systemctl daemon-reload") < off.index("before")
    assert "owner-token.sha256" in off and "LoadCredential" in off


@pytest.mark.parametrize("file", [".env.example", "docs/LIVE-WORKSHOP.md", "docs/ENV.md"])
def test_local_ready_defaults(file):
    lines = (DEPLOY.parent / file).read_text().splitlines()
    for name, value in (
        ("SAY_UNCHEESE_READY_ROOM", "0"),
        ("SAY_UNCHEESE_READY_ROOM_SECONDS", "21600"),
    ):
        if file == "docs/ENV.md":
            (row,) = [line for line in lines if line.startswith(f"| `{name}` |")]
            assert row.endswith(f"| no | {value} |")
        else:
            assert lines.count(f"{name}={value}") == 1


def apt_packages():
    source = (DEPLOY / "provision.sh").read_text()
    block = source.split("apt-get install -y -q --no-install-recommends \\\n")[1]
    lines = []
    for line in block.splitlines():
        lines.append(line.rstrip("\\").strip())
        if not line.endswith("\\"):
            break
    return " ".join(lines).split()


def test_buildkit_dockerfiles_get_buildx():
    # The worker builds every image below with the Ubuntu docker.io engine. That package has
    # no buildx plugin, so `docker build` falls back to the legacy builder, which rejects
    # BuildKit-only flags such as `COPY --chmod` (deploy of f4c45c6 failed on this).
    dockerfiles = sorted((DEPLOY.parent / "sandbox").rglob("Dockerfile*"))
    assert dockerfiles
    needs = [
        path.name
        for path in dockerfiles
        if re.search(r"--chmod=|^# syntax=|RUN --mount=", path.read_text(), re.M)
    ]
    assert needs, "expected at least one BuildKit-only Dockerfile; update this test if none remain"
    packages = apt_packages()
    assert "docker.io" in packages
    assert "docker-buildx" in packages


def test_check_worker_accepts_the_plugin_link():
    # provision.sh links extensions/openshell to a versioned copy under plugins/, so the
    # worker check must treat that tree as installed (8650573 failed this row on su-worker).
    assert "dest=$PREFIX/plugins/openshell-" in (DEPLOY / "provision.sh").read_text()
    check = (DEPLOY / "check_worker.sh").read_text()
    allowed = check.split("bad_symlinks() {")[1].split("esac")[0]
    assert '"$PREFIX"/plugins/*' in allowed


@pytest.mark.parametrize("operation", ["symlink", "replace"])
def test_failed_swap_restores_unmanaged_folder(tmp_path, monkeypatch, operation):
    target = tmp_path / "new"
    link = tmp_path / "openshell"
    target.mkdir()
    link.mkdir()
    (link / "original").touch()
    error = OSError("switch failed")

    def fail(*args):
        raise error

    with monkeypatch.context() as patch:
        patch.setattr(plugin_tree.os, operation, fail)
        with pytest.raises(OSError) as caught:
            plugin_tree.swap(target, link)
    assert caught.value is error
    assert not link.is_symlink() and (link / "original").is_file()
    assert set(tmp_path.iterdir()) == {target, link}


@pytest.mark.parametrize(
    ("stub", "passed"),
    [
        ("PATH=/missing", False),
        ("ss() { return 1; }", False),
        ("ss() { echo 'LISTEN 0 1 *:80'; }", False),
        ("ss() { echo 'LISTEN 0 1 127.0.0.1:80'; echo 'LISTEN 0 1 *:443'; }", True),
    ],
)
def test_worker_listener_check(stub, passed):
    script = (DEPLOY / "check_worker.sh").read_text()
    setup = script.split("in_group()")[0]
    check = script.split('check "caddy active"', 1)[1].split("\n", 1)[1]
    result = subprocess.run(
        ["bash", "-c", setup + stub + "\n" + check], capture_output=True, text=True
    )
    assert result.returncode == int(not passed)
    label = "PASS" if passed else "FAIL"
    assert result.stdout.splitlines()[0] == f"{label} only 22 and 443 listening publicly"
