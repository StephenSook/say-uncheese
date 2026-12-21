"""Run the release from an isolated Git clone with local stand-ins for both hosts."""

import json
import os
import select
import shlex
import shutil
import subprocess
import sys
import time
import tomllib
from pathlib import Path

import pytest

LOCK = ".cache/say-uncheese/front.lock"
FILES = [
    "scripts/deploy_front.sh",
    "scripts/gen_front_config.py",
    "scripts/check_front.py",
    "scripts/netlify_deploy_budget.py",
    "deploy/front.toml",
    "versions.lock",
    "netlify.toml",
    "vercel.json",
]


def git(root, *args, data=None):
    return subprocess.check_output(["git", *args], cwd=root, input=data).decode().strip()


@pytest.fixture
def release_env(tmp_path):
    origin = tmp_path / "origin"
    repo = tmp_path / "repo"
    tools = tmp_path / "bin"
    tools.mkdir()
    git_bin = Path(git(tmp_path, "--exec-path")) / "git"
    if git_bin.is_file():
        (tools / "git").symlink_to(git_bin.resolve())
    (tools / "python3").symlink_to(sys.executable)
    stub = Path(__file__).with_name("fake_front.py").read_text()
    (tools / "fake_front.py").write_text(stub)
    for name in ["vercel", "netlify", "npm"]:
        path = tools / name
        path.write_text("#!/usr/bin/env python3\n" + stub)
        path.chmod(0o700)
    git(tmp_path, "init", "--bare", "-q", "-b", "main", str(origin))
    # Import only the release inputs. Replace HTTP at the boundary in the exported copy.
    stream = bytearray(b"commit refs/heads/main\ncommitter Fixture <> 1 +0000\ndata 4\ntest\n")
    for name in [*FILES, "web/example"]:
        content = b"" if name == "web/example" else Path(name).read_bytes()
        if name.endswith("check_front.py"):
            content = content.replace(
                b'if __name__ == "__main__":',
                f"sys.path.insert(0, {str(tools)!r})\nfrom fake_front import fetch\n"
                'if __name__ == "__main__":'.encode(),
            )
            assert b"from fake_front import fetch" in content
        stream.extend(f"M 100644 inline {name}\ndata {len(content)}\n".encode() + content + b"\n")
    git(origin, "fast-import", "--quiet", data=bytes(stream) + b"\ndone\n")
    git(tmp_path, "clone", "-q", "--local", str(origin), str(repo))
    (repo / "web/untracked").touch()
    env = {
        "HOME": str(tmp_path),
        "PATH": f"{tools}:/usr/bin:/bin",
        "TMPDIR": str(tmp_path),
        "VITE_SAY_UNCHEESE_APPROVAL_TIMEOUT": "99",
        "INHERITED": "unexpected",
    }
    (tools / "calls").touch()
    return env


@pytest.fixture
def release(tmp_path, release_env):
    tools = tmp_path / "bin"

    def run(case="normal", *args):
        (tools / "case").write_text(case)
        # The fake Netlify returns exactly as many deploys as the configured cap.
        cap = tomllib.loads(Path("deploy/front.toml").read_text())["monthly_cap"]
        (tools / "cap").write_text(str(cap))
        if case == "relative":
            release_env["TMPDIR"] = ".."
        result = subprocess.run(
            ["bash", "scripts/deploy_front.sh", *args],
            cwd=tmp_path / "repo",
            env=release_env,
            text=True,
            capture_output=True,
            timeout=30,
            umask=0o022,
        )
        return result, (tools / "calls").read_text()

    return run


@pytest.mark.parametrize(
    "case", ["vercel-beta", "netlify-beta", "vercel-exit", "netlify-exit", "org", "project"]
)
def test_preflight_stops(release, case):
    result, calls = release(case)
    assert result.returncode != 0 and " deploy " not in calls
    if case in {"org", "project"}:
        assert "project inspect" in calls and "--json" in calls
    else:
        assert "--version" in calls


@pytest.mark.parametrize("case", ["cap", "page-error", "prior-month"])
def test_budget_pages(release, case):
    result, calls = release(case)
    assert "page 1 100" in calls
    assert "private response" not in result.stdout + result.stderr
    if case == "prior-month":
        assert result.returncode == 0 and "page 2" not in calls
    else:
        assert "page 2 100" in calls
        assert result.returncode != 0 and " deploy " not in calls


def test_host_environment(release, tmp_path):
    result, calls = release("check")
    assert result.returncode != 0 and V_BACK in calls and N_BACK in calls
    hosts = [
        line.split()[0] for line in calls.splitlines() if line.startswith(("vercel ", "netlify "))
    ]
    records = (tmp_path / "bin/hosts").read_text().splitlines()
    assert [json.loads(row) for row in records] == [[host, str(tmp_path)] for host in hosts]


@pytest.mark.parametrize("case", ["normal", "check"])
def test_pinned_targets(release, release_env, case):
    release_env.update(VERCEL_ORG_ID="wrong", VERCEL_PROJECT_ID="wrong", NETLIFY_SITE_ID="wrong")
    result, calls = release(case)
    if case == "check":
        assert result.returncode != 0 and V_BACK in calls and N_BACK in calls
    else:
        assert result.returncode == 0, result.stderr
    config = tomllib.loads(Path("deploy/front.toml").read_text())
    assert "inherited" not in calls
    assert "netlify api listSiteDeploys" in calls
    assert f"linked {config['vercel_org_id']} {config['vercel_project_id']}" in calls
    site = config["netlify_site_id"]
    assert f"netlify deploy --prod --no-build --dir web/dist --site {site}" in calls


def test_npm_preflight_stops_before_install(release, tmp_path):
    result, calls = release("npm-home")
    assert result.returncode != 0 and "npm --version" in calls
    assert "npm ci" not in calls and "npm run" not in calls and " deploy " not in calls
    assert "version manager" in result.stderr and "real HOME" in result.stderr
    assert "node and npm" in result.stderr and "PATH" in result.stderr
    assert "private detail" not in result.stdout + result.stderr
    info = json.loads((tmp_path / "bin/--version").read_bytes())
    assert Path(info["home"]) == Path(info["work"]) / "home" != tmp_path
    assert not Path(info["work"]).exists()


def test_build_environment(release, tmp_path):
    result, calls = release()
    assert result.returncode == 0, result.stderr
    assert calls.index("npm --version") < calls.index("npm ci") < calls.index("npm run build")
    for name in ["--version", "ci", "run"]:
        info = json.loads((tmp_path / "bin" / name).read_bytes())
        home = Path(info["home"])
        assert home != tmp_path and home == Path(info["work"]) / "home"
        assert info["mode"] == 0o700
        assert Path(info["cache"]).parent == home
        assert not home.exists()
        names = set(info["names"])
        # Python may add these names even when launched with env -i.
        assert names - {"LC_CTYPE", "__CF_USER_TEXT_ENCODING"} == {
            "HOME",
            "npm_config_cache",
            "PATH",
            "SAY_UNCHEESE_BUILD_SHA",
            "VITE_SAY_UNCHEESE_API_ORIGIN",
        }


def test_netlify_stage(release, tmp_path):
    result, calls = release()
    assert result.returncode == 0, result.stderr
    assert "netlify deploy --prod --no-build --dir web/dist" in calls
    stage = json.loads((tmp_path / "bin/stage").read_bytes())
    work = json.loads((tmp_path / "bin/ci").read_bytes())["work"]
    assert stage["paths"] == [
        "netlify.toml",
        "web",
        "web/dist",
        "web/dist/app.js",
        "web/dist/front-manifest.json",
        "web/dist/front.json",
        "web/dist/index.html",
    ]
    assert stage["config"] == Path("netlify.toml").read_text()
    assert Path(stage["cwd"]).parent == Path(work)
    assert stage["mode"] == 0o700


def test_linked_output_stops_before_publish(release):
    result, calls = release("linked-output")
    assert result.returncode != 0 and " deploy " not in calls
    assert "symlink" in result.stderr


def test_private_workspace(release):
    result, calls = release()
    assert result.returncode == 0, result.stderr
    assert "private True" in calls and "untracked False" in calls


def assert_lock_refusal(result, calls, lock):
    assert result.returncode != 0 and not calls
    assert "Traceback" not in result.stderr
    assert str(lock) in result.stderr
    directory = shlex.quote(str(lock))
    assert f"rm -f -- {directory}/pid && rmdir -- {directory}" in result.stderr


def test_export_survives_a_reader_that_stops_early(release, release_env, tmp_path):
    # macOS tar stops at the end marker. Pad the archive past any pipe size to show it every time.
    padded = tmp_path / "padded"
    padded.mkdir()
    git_bin = shutil.which("git", path=release_env["PATH"])
    assert git_bin
    (padded / "git").write_text(
        f'#!/bin/bash\nset -e\n{shlex.quote(git_bin)} "$@"\n'
        'if [ "$1" = archive ]; then head -c 1048576 /dev/zero; fi\n'
    )
    (padded / "git").chmod(0o700)
    release_env["PATH"] = f"{padded}:{release_env['PATH']}"
    result, calls = release()
    assert result.returncode == 0, result.stderr
    assert " deploy " in calls


@pytest.mark.parametrize("together", [False, True], ids=["held", "race"])
def test_concurrent_releases(release_env, tmp_path, together):
    # Pause the owner at fetch, after taking the lock and before any host call.
    tools = tmp_path / "bin"
    (tools / "case").write_text("normal")
    gate = tmp_path / "gate"
    gate.mkdir()
    wrapper = gate / "git"
    git_bin = shutil.which("git", path=release_env["PATH"])
    assert git_bin
    wrapper.write_text(
        '#!/bin/bash\nif [ "$1" = fetch ]; then echo ready; read -r go || exit 1; fi\n'
        f'exec {shlex.quote(git_bin)} "$@"\n'
    )
    wrapper.chmod(0o700)
    release_env["PATH"] = f"{gate}:{release_env['PATH']}"
    lock = tmp_path / LOCK

    def start():
        return subprocess.Popen(
            ["bash", "-c", "read -r start && exec bash scripts/deploy_front.sh"],
            cwd=tmp_path / "repo",
            env=release_env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    with start() as first, start() as second:
        first.stdin.write("start\n")
        first.stdin.flush()
        if not together:
            assert select.select([first.stdout], [], [], 10)[0]
            assert first.stdout.readline() == "ready\n"
        second.stdin.write("start\n")
        second.stdin.flush()
        ready, _, _ = select.select([first.stderr, second.stderr], [], [], 10)
        assert len(ready) == 1
        loser, owner = (first, second) if ready[0] is first.stderr else (second, first)
        _, error = loser.communicate(timeout=10)
        assert loser.returncode != 0 and str(lock) in error
        assert f"owner PID {owner.pid}" in error
        assert (lock / "pid").read_text() == str(owner.pid)
        assert not (tools / "calls").read_text()
        _, error = owner.communicate("go\n", timeout=30)
        assert owner.returncode == 0, error
    calls = (tools / "calls").read_text()
    for host in ("vercel", "netlify"):
        assert calls.count(f"{host} --version") == calls.count(f"{host} deploy") == 1
    assert not lock.exists()


def test_held_lock(release, tmp_path):
    lock = tmp_path / LOCK
    lock.mkdir(parents=True)
    (lock / "pid").write_text(str(os.getpid()))
    result, calls = release("relative")
    assert_lock_refusal(result, calls, lock)
    assert f"PID {os.getpid()}" in result.stderr
    assert (lock / "pid").read_text() == str(os.getpid())


@pytest.mark.parametrize("contents", [None, "", "invalid"])
def test_incomplete_lock(release, tmp_path, contents):
    lock = tmp_path / LOCK
    lock.mkdir(parents=True)
    if contents is not None:
        (lock / "pid").write_text(contents)
    result, calls = release()
    assert_lock_refusal(result, calls, lock)
    assert lock.exists()


@pytest.mark.parametrize("contents", [None, ""])
def test_abandoned_lock(release, tmp_path, contents):
    lock = tmp_path / LOCK
    lock.mkdir(parents=True)
    if contents is not None:
        (lock / "pid").write_text(contents)
    old = time.time() - 61
    os.utime(lock, (old, old))
    result, calls = release()
    assert result.returncode == 0 and "netlify deploy" in calls
    assert not lock.exists()


def test_stale_lock(release, tmp_path):
    lock = tmp_path / LOCK
    lock.mkdir(parents=True)
    (lock / "pid").write_text("2147483647")
    result, _ = release()
    assert result.returncode == 0 and not lock.exists()


def test_uses_fetched_main(release, tmp_path):
    repo = tmp_path / "repo"
    git(repo, "config", "--unset-all", "remote.origin.fetch")
    git(repo, "update-ref", "-d", "refs/remotes/origin/main")
    result, calls = release()
    assert result.returncode == 0 and "vercel deploy" in calls, result.stderr


def test_failed_command_has_limited_output(release):
    result, calls = release("noisy")
    assert result.returncode != 0 and "netlify deploy" in calls
    assert "diagnostic" not in result.stdout + result.stderr
    assert "netlify deploy failed" in result.stderr


@pytest.mark.parametrize(
    ("case", "step"),
    [
        ("failed-build", "npm run build"),
        ("missing-project", "vercel project inspect"),
        ("site-error", "netlify api getSite"),
    ],
)
def test_cli_failure(release, case, step):
    result, calls = release(case)
    assert result.returncode != 0 and step in calls
    assert "private detail" not in result.stderr + result.stdout
    assert f"{step} failed" in result.stderr
    assert "vercel link" not in calls and " deploy " not in calls


def test_wrong_project_before_link(release):
    result, calls = release("project")
    assert result.returncode != 0 and "vercel project inspect" in calls
    assert "vercel link" not in calls


def test_non_object_site(release):
    result, calls = release("site-list", "--first-release")
    assert result.returncode != 0 and SITE in calls
    assert result.stderr.strip() == "Invalid Netlify site response"
    assert "listSiteDeploys" not in calls and " deploy " not in calls


def test_wrong_site(release):
    result, calls = release("wrong-site")
    assert SITE in calls and result.returncode != 0
    assert "Netlify site ID" in result.stderr
    assert "listSiteDeploys" not in calls and " deploy " not in calls


def test_unsafe_id(release):
    result, calls = release("unsafe-id")
    assert ALIAS in calls and result.returncode != 0
    assert "private.invalid" not in result.stdout + result.stderr
    assert " deploy " not in calls


ALIAS = "vercel inspect https://say-uncheese-web.vercel.app"
SITE = "netlify api getSite"
V_BACK = "vercel promote v-old --yes --scope ssookra-7703s-projects"
V_GO = "vercel promote https://new.vercel.app --yes --scope ssookra-7703s-projects"
N_BACK = "netlify api restoreSiteDeploy"


def test_release(release, tmp_path):
    result, calls = release()
    assert result.returncode == 0, result.stderr
    assert ALIAS in calls and SITE in calls
    assert calls.index("vercel project inspect") < calls.index("vercel link")
    assert max(calls.index(ALIAS), calls.index(SITE)) < calls.index("vercel deploy")
    assert calls.index("vercel deploy") < calls.index(V_GO) < calls.index("netlify deploy")
    assert calls.index("netlify deploy") < calls.index("GET ")
    deploy = next(line for line in calls.splitlines() if line.startswith("vercel deploy"))
    assert "--prod" in deploy and "--skip-domain" in deploy
    for host in ["vercel", "netlify"]:
        assert f"GET {host} /front-manifest.json" in calls
        assert f"GET {host} /app.js" in calls
    assert "rollback" not in calls and V_BACK not in calls and N_BACK not in calls
    assert (tmp_path / LOCK).parent.stat().st_mode & 0o777 == 0o700
    assert not (tmp_path / LOCK).exists()


@pytest.mark.parametrize("case", ["no-vercel", "no-netlify", "bad-id", "alias-error", "site-error"])
def test_prior_state_required(release, case):
    args = () if case.startswith("no-") else ("both", "--first-release")
    result, calls = release(case, *args)
    assert result.returncode != 0 and " deploy " not in calls
    assert "usage:" not in result.stderr
    assert (SITE if case in {"no-netlify", "site-error"} else ALIAS) in calls
    if case == "bad-id":
        assert "id" in result.stderr and "uid" in result.stderr


def test_first_release(release):
    result, calls = release("no-vercel", "--first-release")
    assert result.returncode == 0, result.stderr
    assert "Vercel" in result.stderr and "nothing to restore" in result.stderr
    assert "netlify deploy" in calls


def test_failed_second_publish(release, tmp_path):
    result, calls = release("noisy")
    assert result.returncode != 0
    assert V_BACK in calls and N_BACK not in calls
    assert ALIAS in calls.split(V_BACK)[1]
    # The Netlify upload failed before publishing, so Netlify never changed.
    assert "Vercel restored" in result.stderr and "Netlify unchanged" in result.stderr
    assert not (tmp_path / LOCK).exists()


@pytest.mark.parametrize("case", ["check", "late-failure", "rollback-noop"])
def test_restore_and_verify(release, case):
    result, calls = release(case)
    assert result.returncode != 0
    boundary = "netlify deploy" if case == "late-failure" else "GET netlify /app.js"
    assert boundary in calls
    recovery = calls.split(boundary)[1]
    for lookup, action in [(ALIAS, V_BACK), (SITE, N_BACK)]:
        assert action in recovery
        before, after = recovery.split(action)
        assert lookup in before and lookup in after
    assert "restore 4c20d7bb-3f7f-4e68-8e2a-36602533590e n-old" in calls
    assert "before=v-old created=v-new now=v-old" in result.stderr
    now = "n-new" if case == "rollback-noop" else "n-old"
    assert f"before=n-old created=n-new now={now}" in result.stderr
    assert "Vercel restored" in result.stderr
    if case == "rollback-noop":
        assert "Netlify not restored" in result.stderr and "verify" in result.stderr
    else:
        assert "Netlify restored" in result.stderr


@pytest.mark.parametrize("host", ["vercel", "netlify"])
def test_moved_host(release, host):
    result, calls = release("moved-" + host)
    assert result.returncode != 0 and "GET netlify /app.js" in calls
    assert (V_BACK in calls) == (host == "netlify")
    assert (N_BACK in calls) == (host == "vercel")
    assert host.capitalize() + " not restored" in result.stderr and "moved" in result.stderr
    assert f"before={host[0]}-old created={host[0]}-new now=other" in result.stderr


def test_failed_first_publish_with_receipt(release):
    result, calls = release("failed-vercel")
    assert result.returncode != 0 and "netlify deploy" not in calls
    # A staged deploy never moved production, so there is nothing to put back.
    assert V_GO not in calls and V_BACK not in calls and N_BACK not in calls
    assert "Vercel unchanged before=v-old created=v-new now=v-old" in result.stderr
    assert "before=n-old created=none now=n-old" in result.stderr


def test_release_after_a_rollback(release):
    # Vercel stops auto-assigning production after a rollback; the explicit promote still lands.
    result, calls = release("pinned-vercel")
    assert result.returncode == 0, result.stderr
    assert V_GO in calls and "rollback" not in calls and V_BACK not in calls


def test_failed_promote(release):
    result, calls = release("promote-error")
    assert result.returncode != 0 and V_GO in calls
    assert "netlify deploy" not in calls and V_BACK not in calls
    assert "vercel promote failed" in result.stderr
    assert "private detail" not in result.stderr
    assert "Vercel unchanged before=v-old created=v-new now=v-old" in result.stderr


def test_lost_site(release):
    result, calls = release("lost-site")
    assert result.returncode != 0 and "netlify deploy" in calls
    assert N_BACK not in calls and V_BACK in calls
    assert "netlify api getSite failed" in result.stderr
    assert "before=n-old created=n-new now=unknown" in result.stderr


def test_failed_repair(release):
    result, calls = release("repair", "netlify")
    assert result.returncode != 0 and "netlify deploy" in calls and "vercel deploy" not in calls
    assert "vercel promote" not in calls and N_BACK in calls
    assert SITE in calls.split(N_BACK)[1]


@pytest.mark.parametrize("host", ["vercel", "netlify"])
def test_unknown_receipt(release, host):
    result, calls = release("unknown-" + host)
    assert result.returncode != 0
    assert N_BACK not in calls
    if host == "vercel":
        # The unidentified deploy was staged, so production never left the prior deployment.
        assert "Vercel unchanged before=v-old created=unknown now=v-old" in result.stderr
        assert "netlify deploy" not in calls and "vercel promote" not in calls
    else:
        assert "Netlify not restored" in result.stderr
        assert "before=n-old created=unknown now=n-new" in result.stderr
        assert V_BACK in calls


def test_restore_error_after_change(release):
    result, calls = release("restore-error")
    assert result.returncode != 0 and N_BACK in calls
    assert SITE in calls.split(N_BACK)[1]
    assert "netlify api restoreSiteDeploy failed" in result.stderr
    assert "before=n-old created=n-new now=n-old" in result.stderr
    assert "Netlify restored" in result.stderr and "Vercel restored" in result.stderr


def test_relative_tmpdir_cleanup(release, tmp_path):
    result, _ = release("relative")
    assert result.returncode == 0, result.stderr
    assert not list(tmp_path.glob("front.*"))
    assert not (tmp_path / LOCK).exists()
