"""Run the release from an isolated Git clone with local stand-ins for both hosts."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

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
def release(tmp_path):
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
    calls = tools / "calls"
    calls.touch()

    def run(case="normal", *args):
        (tools / "case").write_text(case)
        result = subprocess.run(
            ["bash", "scripts/deploy_front.sh", *args],
            cwd=repo,
            env=env,
            text=True,
            capture_output=True,
            timeout=30,
            umask=0o022,
        )
        return result, calls.read_text()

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


def test_build_environment(release, tmp_path):
    result, calls = release()
    assert result.returncode == 0, result.stderr
    assert "npm ci" in calls and "npm run build" in calls
    for name in ["ci", "run"]:
        names = set(json.loads((tmp_path / "bin" / name).read_bytes()))
        # Python may add these names even when launched with env -i.
        assert names - {"LC_CTYPE", "__CF_USER_TEXT_ENCODING"} == {
            "HOME",
            "PATH",
            "SAY_UNCHEESE_BUILD_SHA",
            "VITE_SAY_UNCHEESE_API_ORIGIN",
        }


def test_private_workspace(release):
    result, calls = release()
    assert result.returncode == 0, result.stderr
    assert "private True" in calls and "untracked False" in calls


def test_held_lock(release, tmp_path):
    lock = tmp_path / "say-uncheese-front.lock"
    lock.mkdir()
    (lock / "pid").write_text(str(os.getpid()))
    result, calls = release()
    assert result.returncode != 0 and "lock" in result.stderr and not calls
    assert (lock / "pid").read_text() == str(os.getpid())


def test_stale_lock(release, tmp_path):
    lock = tmp_path / "say-uncheese-front.lock"
    lock.mkdir()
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
    assert (result.stdout + result.stderr).count("diagnostic") <= 20
