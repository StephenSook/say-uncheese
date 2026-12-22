"""Exercise releases without cloud credentials, root privileges or listening sockets."""

import fcntl
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from deploy.tests import caddy_behaviour
from services.background.server import BackgroundApp
from services.picture import server
from services.picture.server import PictureApp
from tests.picture.wsgi import request

DEPLOY = Path(__file__).resolve().parents[1]
OWNER_CONF = Path("etc/systemd/system/say-uncheese-api.service.d/owner.conf")


@pytest.mark.parametrize("origin", [PictureApp, BackgroundApp])
def test_version(origin, tmp_path, monkeypatch):
    marker = tmp_path / "RELEASE"
    monkeypatch.setattr(server, "RELEASE", marker, raising=False)
    assert request(origin(tmp_path), "/version") == [b"unknown"]
    marker.write_text("a" * 40 + "\n")
    running = origin(tmp_path)
    marker.write_text("b" * 40 + "\n")
    # The old process must not report the new SHA before it restarts.
    assert request(running, "/version") == [b"a" * 40]
    assert request(origin(tmp_path), "/version") == [b"b" * 40]
    request(running, "/version", status=404, method="POST")


def test_public_version():
    assert ("GET", "/version") in caddy_behaviour.ALLOWED
    template = (DEPLOY / "Caddyfile.tmpl").read_text()
    for host, port in [("pictures", 8090), ("backgrounds", 8092)]:
        site = template.split(host + ".${VM_HOST}:443 {")[1].split("\n}")[0]
        assert "@version {\n\t\tmethod GET\n\t\tpath /version\n" in site
        assert f"reverse_proxy @version 127.0.0.1:{port} " in site


@pytest.fixture
def worker(tmp_path):
    """Use a private Git object database. Never touch the checkout's index or refs."""
    repo = tmp_path / "repo"
    repo.mkdir()
    db = tmp_path / "objects.git"
    subprocess.run(["git", "init", "-q", "--bare", db], check=True)
    vm = tmp_path / "worker"
    vm.mkdir()
    fake = tmp_path / "gcloud"
    fake.write_text(f"#!{sys.executable} -B\n" + (DEPLOY / "tests/fake_gcloud.py").read_text())
    fake.chmod(0o755)
    env = {
        "GIT_DIR": str(db),
        "GIT_WORK_TREE": str(repo),
        "PATH": f"{tmp_path}:{Path(sys.executable).parent}:{os.environ['PATH']}",
        "FAKE_VM": str(vm),
        "VM_HOST": "worker.invalid",
    }

    def git(*args, data=""):
        return subprocess.run(
            ["git", *args],
            cwd=repo,
            env=env,
            input=data,
            text=True,
            capture_output=True,
            check=True,
        ).stdout.strip()

    def revision(label, parent=""):
        provision = f"""set -eu
[ "$(readlink "$FAKE_VM/prefix/app")" = "$SU_RELEASE_DIR" ]
[ "$SU_RELEASE_DIR/deploy/provision.sh" = "$0" ]
echo "provision {label} $VM_HOST" >> "$FAKE_VM/events"
if [ "${{FAIL_PROVISION:-}}" = "{label}" ]; then exit 1; fi
if [ "${{NO_RESTART:-}}" != "{label}" ]; then
    cat "$FAKE_VM/prefix/app/RELEASE" > "$FAKE_VM/served"
fi
"""
        blob = git("hash-object", "-w", "--stdin", data=provision)
        units = git("mktree", data=f"100644 blob {blob}\tsay-uncheese-worker.service\n")
        deploy = git(
            "mktree", data=f"100755 blob {blob}\tprovision.sh\n040000 tree {units}\tsystemd\n"
        )
        tree = git("mktree", data=f"040000 tree {deploy}\tdeploy\n")
        ancestry = f"parent {parent}\n" if parent else ""
        ident = "fixture <> 1 +0000"
        content = f"tree {tree}\n{ancestry}author {ident}\ncommitter {ident}\n\n{label}\n"
        return git("hash-object", "-w", "-t", "commit", "--stdin", data=content)

    first = revision("first")
    second = revision("second", first)
    third = revision("third", second)
    fourth = revision("fourth", third)
    side = revision("side", first)
    git("remote", "add", "origin", str(db))
    git("symbolic-ref", "HEAD", "refs/heads/work")
    git("update-ref", "refs/heads/main", fourth)
    git("update-ref", "HEAD", second)
    git("update-ref", "refs/remotes/origin/main", second)
    git("read-tree", "-u", "-m", "HEAD")
    assert git("status", "--porcelain") == ""

    def run(*args, script="deploy.sh", cwd=repo, **options):
        return subprocess.run(
            ["bash", DEPLOY / script, *args],
            cwd=cwd,
            env={**env, **options},
            text=True,
            capture_output=True,
            timeout=15,
        )

    prefix = vm / "prefix"
    yield SimpleNamespace(
        git=git,
        run=run,
        repo=repo,
        vm=vm,
        prefix=prefix,
        first=first,
        second=second,
        third=third,
        fourth=fourth,
        side=side,
        calls=lambda: [json.loads(line) for line in (vm / "calls").read_text().splitlines()],
        events=lambda: (vm / "events").read_text().splitlines(),
    )
    for directory in prefix.rglob("*"):
        if directory.is_dir() and not directory.is_symlink():
            directory.chmod(0o755)


def test_deploy_and_rollback(worker):
    w = worker
    app = w.prefix / "app"
    previous = w.prefix / "previous"
    first = w.prefix / "releases" / w.first
    second = w.prefix / "releases" / w.second
    app.mkdir(parents=True)
    (app / "legacy").touch()
    for sha, label, target in [(w.first, "first", first), (w.second, "second", second)]:
        result = w.run(sha[:12])
        assert result.returncode == 0, result.stderr
        assert app.readlink() == target
        assert (target / "RELEASE").read_text().strip() == sha
        assert (w.prefix / "app.before-releases/legacy").is_file()
        assert f"provision {label} worker.invalid" in w.events()
        for path in [target, *target.rglob("*")]:
            assert not path.stat().st_mode & 0o222
        prefix = f"su-src-{sha}/"
        members = json.loads((w.vm / "members").read_text())
        assert prefix + "deploy/provision.sh" in members
        assert all(name == prefix[:-1] or name.startswith(prefix) for name in members)
        scp, ssh = w.calls()[-2:]
        assert scp[:2] == ["compute", "scp"]
        assert re.fullmatch(rf"su-src-{sha}-[0-9a-f]{{32}}\.tar", Path(scp[-2]).name)
        assert scp[-1] == "su-worker:/tmp/"
        assert ssh[:2] == ["compute", "ssh"] and "su-worker" in ssh
    assert previous.readlink() == first
    events = w.events()
    assert any(event.startswith("chown -R root:root ") for event in events)
    swap = next(i for i, event in enumerate(events) if event.startswith(f"ln -sfn {second} "))
    temp = events[swap].split()[-1]
    assert events[swap + 1] == f"mv -T {temp} {app}"
    provision = events.index("provision second worker.invalid")
    checked = events.index("probe http://127.0.0.1:8092/version", provision)
    assert swap < provision < checked
    assert checked < events.index(f"mv -T {w.prefix}/.previous.new {previous}")
    assert checked < events.index(f"mv -T {w.prefix}/.good.new {w.prefix}/good", provision)
    assert (w.prefix / "good").readlink() == second
    assert w.run(w.second).returncode == 0
    assert previous.readlink() == first

    conf = w.vm / OWNER_CONF
    conf.parent.mkdir(parents=True)
    conf.write_text("old")
    before = len(w.events())
    result = w.run(script="rollback.sh", VM_HOST="")
    assert result.returncode == 0, result.stderr
    assert not conf.parent.exists()
    assert app.readlink() == first
    actions = w.events()[before:]
    assert actions[:2] == [f"ln -sfn {first} {temp}", f"mv -T {temp} {app}"]
    assert actions[2:11] == [
        "systemctl stop say-uncheese-api.service",
        "systemctl daemon-reload",
        "provision first worker.invalid",
        "systemctl restart say-uncheese-worker.service",
        "socket /run/say-uncheese/worker.sock",
        "systemctl restart say-uncheese-api.service",
        "probe http://127.0.0.1:8080/status.json",
        "probe http://127.0.0.1:8090/version",
        "probe http://127.0.0.1:8092/version",
    ]
    assert (w.prefix / "good").readlink() == first
    assert not previous.is_symlink()
    for args in w.calls():
        assert "--tunnel-through-iap" in args
        assert args[args.index("--project") + 1] == "say-uncheese-2026"
        assert args[args.index("--zone") + 1] == "us-east1-b"


@pytest.mark.parametrize("failure", ["remove", "reload"])
def test_owner_cleanup_failure_stops_activation(worker, failure):
    conf = worker.vm / OWNER_CONF
    conf.parent.mkdir(parents=True)
    if failure == "remove":
        conf.mkdir()  # rm -f must fail even as root.
    else:
        conf.write_text("old")
        (worker.vm / "fail-reload").touch()
    result = worker.run(worker.first)
    assert result.returncode != 0
    assert not any(event.startswith("provision ") for event in worker.events())
    if failure == "remove":
        assert "owner.conf" in result.stderr
    else:
        assert "systemctl daemon-reload" in worker.events()
        assert not conf.exists()


def test_archive_from_subdirectory(worker):
    result = worker.run(worker.first, cwd=worker.repo / "deploy")
    assert result.returncode == 0, result.stderr
    assert (worker.prefix / "app/deploy/provision.sh").is_file()


def test_overrides(worker):
    result = worker.run(worker.first, PROJECT="demo", ZONE="test-zone", INSTANCE="other")
    assert result.returncode == 0, result.stderr
    scp, ssh = worker.calls()
    assert scp[-1] == "other:/tmp/" and "other" in ssh
    for args in (scp, ssh):
        assert args[args.index("--project") + 1] == "demo"
        assert args[args.index("--zone") + 1] == "test-zone"


@pytest.mark.parametrize("reason", ["dirty", "ancestor", "VM_HOST"])
def test_refuse_before_upload(worker, reason):
    if reason == "dirty":
        (worker.repo / "untracked").touch()
    options = {"VM_HOST": "bad host"} if reason == "VM_HOST" else {}
    result = worker.run(worker.side if reason == "ancestor" else worker.first, **options)
    assert result.returncode != 0 and reason in result.stderr
    assert not (worker.vm / "calls").exists()


def test_bad_upload(worker):
    result = worker.run(worker.first, CORRUPT="1")
    assert result.returncode != 0 and "checksum" in result.stderr
    assert not (worker.prefix / "app").is_symlink()
    assert not (worker.prefix / "releases" / worker.first).exists()
    assert not list(worker.vm.glob("su-src-*.tar"))


def test_leftover_stage(worker):
    stray = worker.prefix / "releases/.stage.abandoned"
    stray.mkdir(parents=True)
    (stray / "RELEASE").write_text("incomplete")
    result = worker.run(worker.first)
    assert result.returncode == 0, result.stderr
    assert (stray / "RELEASE").read_text() == "incomplete"
    assert (worker.prefix / "app").readlink() == stray.parent / worker.first
    assert list(stray.parent.glob(".stage.*")) == [stray]


def test_provision_without_restart(worker):
    assert worker.run(worker.first).returncode == 0
    result = worker.run(worker.second, NO_RESTART="second")
    assert result.returncode != 0 and "/version" in result.stderr
    assert (worker.vm / "served").read_text().strip() == worker.first
    assert (worker.prefix / "app").readlink().name == worker.first
    assert (worker.prefix / "good").readlink().name == worker.first
    assert not (worker.prefix / "previous").is_symlink()
    assert worker.events().count("provision first worker.invalid") == 2


def test_failed_provision(worker):
    w = worker
    for sha in (w.first, w.second):
        assert w.run(sha).returncode == 0
    before = len(w.events())
    result = w.run(w.third, FAIL_PROVISION="third", VM_HOST="other.invalid")
    assert result.returncode != 0
    assert (w.prefix / "app").readlink().name == w.second
    assert w.third in result.stderr and w.second in result.stderr
    assert "REVERT FAILED" not in result.stderr
    assert (w.prefix / "previous").readlink().name == w.first
    assert (w.prefix / "good").readlink().name == w.second
    assert (w.vm / "served").read_text().strip() == w.second
    assert not list(w.vm.glob("su-src-*.tar"))
    actions = w.events()[before:]
    assert "provision third other.invalid" in actions
    assert actions[-7:] == [
        "provision second worker.invalid",
        "systemctl restart say-uncheese-worker.service",
        "socket /run/say-uncheese/worker.sock",
        "systemctl restart say-uncheese-api.service",
        "probe http://127.0.0.1:8080/status.json",
        "probe http://127.0.0.1:8090/version",
        "probe http://127.0.0.1:8092/version",
    ]
    assert w.run(w.fourth).returncode == 0
    assert (w.prefix / "previous").readlink().name == w.second
    assert (w.prefix / "good").readlink().name == w.fourth


@pytest.mark.parametrize("script", ["deploy.sh", "rollback.sh"])
def test_failed_promotion(worker, script):
    w = worker
    for sha in (w.first, w.second):
        assert w.run(sha).returncode == 0
    args = [w.third] if script == "deploy.sh" else []
    before = len(w.events())
    result = w.run(*args, script=script, FAIL_SWAP="good", VM_HOST="other.invalid")
    assert result.returncode != 0
    actions = w.events()[before:]
    assert f"mv -T {w.prefix}/.good.new {w.prefix}/good" in actions
    if args:
        assert f"mv -T {w.prefix}/.previous.new {w.prefix}/previous" in actions
    assert (w.prefix / "app").readlink().name == w.second
    assert (w.prefix / "good").readlink().name == w.second
    assert (w.prefix / "previous").readlink().name == w.first
    assert (w.vm / "served").read_text().strip() == w.second
    assert "promotion failed" in result.stderr and f"reverted to {w.second}" in result.stderr


def test_previous_ignores_interrupted_switch(worker):
    for sha in (worker.first, worker.second):
        assert worker.run(sha).returncode == 0
    # A crash left app switched but never confirmed that the target was running.
    app = worker.prefix / "app"
    app.unlink()
    app.symlink_to(worker.prefix / "releases" / worker.first)
    assert worker.run(worker.third).returncode == 0
    assert (worker.prefix / "previous").readlink().name == worker.second


@pytest.mark.parametrize("problem", [{"FAIL_PROVISION": "first"}, {"FAIL_SWAP": "good"}])
@pytest.mark.parametrize("legacy", [True, False])
def test_first_deploy_fails(worker, legacy, problem):
    app = worker.prefix / "app"
    if legacy:
        app.mkdir(parents=True)
        (app / "legacy").write_text("original")
    result = worker.run(worker.first, **problem)
    assert result.returncode != 0 and worker.first in result.stderr
    assert not (worker.prefix / "good").is_symlink()
    assert not app.is_symlink()
    assert not (worker.prefix / "app.before-releases").exists()
    if legacy:
        assert (app / "legacy").read_text() == "original"
        assert worker.events()[-1] == (
            "systemctl restart say-uncheese-picture.service say-uncheese-background.service"
        )
        assert (worker.vm / "served").read_text() == "original"
    else:
        assert not app.exists()
    assert worker.run(worker.second).returncode == 0
    assert not (worker.prefix / "previous").is_symlink()


@pytest.mark.parametrize("problem", [{"STALE": "8092"}, {"FAIL_PROVISION": "first"}])
def test_revert_failed(worker, problem):
    assert worker.run(worker.first).returncode == 0
    result = worker.run(worker.second, NO_RESTART="second", **problem)
    assert result.returncode != 0 and "REVERT FAILED" in result.stderr
    assert worker.first in result.stderr and worker.second in result.stderr
    assert (worker.prefix / "app").readlink().name == worker.first
    assert (worker.prefix / "good").readlink().name == worker.first
    assert not (worker.prefix / "previous").is_symlink()


def test_rollback_twice(worker):
    for sha in (worker.first, worker.second):
        assert worker.run(sha).returncode == 0
    assert worker.run(script="rollback.sh").returncode == 0
    before = worker.events()
    result = worker.run(script="rollback.sh")
    assert result.returncode != 0 and "no previous release" in result.stderr
    assert worker.events() == before


@pytest.mark.parametrize("script", ["deploy.sh", "rollback.sh"])
def test_held_lock(worker, script):
    args = [worker.first] if script == "deploy.sh" else []
    with (worker.vm / "lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        result = worker.run(*args, script=script)
    assert result.returncode == 75 and "another deploy holds the lock" in result.stderr
    assert not worker.prefix.exists()
    assert not list(worker.vm.glob("su-src-*.tar"))


def test_same_sha_lock_loser(worker):
    result = worker.run(worker.first, CONTENDER=str(DEPLOY / "deploy.sh"))
    assert "another deploy holds the lock" in result.stderr
    assert result.returncode == 0, result.stderr
    winner, loser = [Path(call[-2]).name for call in worker.calls() if call[1] == "scp"]
    assert winner != loser
    assert worker.calls()[-1][-1] == f"rm -f /tmp/{loser}"
    assert (worker.vm / "served").read_text().strip() == worker.first
    assert not list(worker.vm.glob("su-src-*.tar"))


def test_invalid_upload_suffix(worker, tmp_path):
    openssl = tmp_path / "openssl"
    openssl.write_text("#!/bin/sh\necho 'bad suffix'\n")
    openssl.chmod(0o755)
    result = worker.run(worker.first)
    assert result.returncode != 0 and "invalid upload suffix" in result.stderr
    assert not (worker.vm / "calls").exists()


@pytest.mark.parametrize("failure", ["scp", "ssh"])
def test_failed_transfer_cleanup(worker, failure):
    result = worker.run(worker.first, FAIL_TRANSFER=failure)
    assert result.returncode == 42
    assert "lock" not in result.stderr
    assert not list(worker.vm.glob("su-src-*.tar"))
    assert not worker.prefix.exists()


def test_fetch_failed(worker):
    worker.git("update-ref", "-d", "refs/heads/main")
    result = worker.run(worker.first)
    assert result.returncode != 0 and "fetch" in result.stderr
    assert not (worker.vm / "calls").exists()


def test_refresh_before_ancestry(worker):
    worker.git("update-ref", "refs/remotes/origin/main", worker.side)
    result = worker.run(worker.side)
    assert result.returncode != 0 and "ancestor" in result.stderr
    assert worker.git("rev-parse", "origin/main") == worker.fourth
    assert not (worker.vm / "calls").exists()


def test_no_previous(worker):
    result = worker.run(script="rollback.sh")
    assert result.returncode != 0 and "previous" in result.stderr


def test_rollback_keeps_hostname_after_failed_redeploy(worker):
    assert worker.run(worker.first, VM_HOST="prior.invalid").returncode == 0
    assert worker.run(worker.second).returncode == 0
    result = worker.run(worker.first, VM_HOST="changed.invalid", FAIL_SWAP="good")
    assert result.returncode != 0 and "promotion failed" in result.stderr
    before = len(worker.events())
    assert worker.run(script="rollback.sh").returncode == 0
    assert "provision first prior.invalid" in worker.events()[before:]


@pytest.mark.parametrize("problem", [{"STALE": "8090"}, {"DOWN": "8092"}])
def test_rollback_requires_both_versions(worker, problem):
    assert worker.run(worker.first, VM_HOST="prior.invalid").returncode == 0
    assert worker.run(worker.second, VM_HOST="saved.invalid").returncode == 0
    before = len(worker.events())
    result = worker.run(script="rollback.sh", FAULT_SHA=worker.first, **problem)
    [port] = problem.values()
    assert result.returncode != 0
    assert f":{port}/version did not serve {worker.first}" in result.stderr
    assert f"reverted to {worker.second}" in result.stderr
    assert (worker.prefix / "app").readlink().name == worker.second
    assert (worker.vm / "served").read_text().strip() == worker.second
    assert (worker.prefix / "good").readlink().name == worker.second
    assert (worker.prefix / "previous").readlink().name == worker.first
    actions = worker.events()[before:]
    assert "provision first prior.invalid" in actions
    assert actions[-7:] == [
        "provision second saved.invalid",
        "systemctl restart say-uncheese-worker.service",
        "socket /run/say-uncheese/worker.sock",
        "systemctl restart say-uncheese-api.service",
        "probe http://127.0.0.1:8080/status.json",
        "probe http://127.0.0.1:8090/version",
        "probe http://127.0.0.1:8092/version",
    ]


@pytest.mark.parametrize("linked", [True, False])
def test_provision_app(tmp_path, linked):
    source = (DEPLOY / "provision.sh").read_text()
    block = source.split("# Asset origins", 1)[1].split("\n", 1)[1].split("systemctl daemon")[0]
    block = block.replace("/etc/", "./etc/")
    (tmp_path / "etc/systemd/system").mkdir(parents=True)
    config = tmp_path / "etc/say-uncheese"
    config.mkdir()
    for name in ["picture", "background"]:
        (config / f"{name}.env").touch()
    release = tmp_path / "releases" / ("a" * 40)
    release.mkdir(parents=True)
    (release / "RELEASE").write_text(release.name + "\n")
    stubs = """
set -eu
SVC_USER=uncheese
id() { return 0; }
chown() { :; }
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
mv() {
    [ "$1" = -T ]
    python3 -B -c 'import os,sys; os.replace(*sys.argv[1:])' "$2" "$3"
}
"""
    env = {
        "PREFIX": str(tmp_path),
        "root": str(DEPLOY.parent),
        "PATH": f"{Path(sys.executable).parent}:{os.environ['PATH']}",
    }
    if linked:
        env["SU_RELEASE_DIR"] = str(release)
    subprocess.run(["bash", "-c", stubs + block], cwd=tmp_path, env=env, check=True)
    app = tmp_path / "app"
    if linked:
        assert app.is_symlink() and app.readlink() == release
        assert not (release / "services").exists()
    else:
        assert not app.is_symlink()
        for kind in ("picture", "background"):
            path = Path("services", kind, "server.py")
            assert (app / path).read_bytes() == (DEPLOY.parent / path).read_bytes()


def test_restart_order_and_socket_timeout(worker):
    assert worker.run(worker.first).returncode == 0
    events = worker.events()
    start = events.index("systemctl restart say-uncheese-worker.service")
    ready = events.index("socket /run/say-uncheese/worker.sock")
    api = events.index("systemctl restart say-uncheese-api.service")
    assert start < ready < api < events.index("probe http://127.0.0.1:8080/status.json")
    result = worker.run(worker.second, DOWN="socket", FAULT_SHA=worker.second)
    assert result.returncode != 0 and "worker.sock" in result.stderr
    assert (worker.prefix / "good").readlink().name == worker.first
    assert worker.events().count("systemctl restart say-uncheese-api.service") == 2


def test_failed_first_workshop_stops_services(worker):
    result = worker.run(worker.first, DOWN="8092")
    assert result.returncode != 0 and "/version" in result.stderr
    assert (
        "systemctl disable --now say-uncheese-api.service say-uncheese-worker.service"
        in worker.events()
    )
