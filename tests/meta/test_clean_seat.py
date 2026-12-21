import subprocess
from pathlib import Path

import pytest
import yaml

from tests.meta.test_core_gate import git, revision

SCRIPT = Path("scripts/clean_seat.sh").resolve()
SECTION = """## Check it yourself

```sh
git clone https://github.com/StephenSook/say-uncheese
cd say-uncheese
git rev-parse --is-shallow-repository
git rev-parse HEAD
git rev-list --count HEAD
echo changed-step > marker
```

```sh
python3 -I -B eval/core_scene.py --verify evidence/core-scene/fixture
```

## Another section

```sh
false
```
"""


def run(tmp_path, section):
    git(tmp_path, "init", "-q", "-b", "main")
    base = revision(tmp_path, {"README.md": "old"})
    target = revision(
        tmp_path,
        {
            "README.md": section,
            "eval/core_scene.py": (
                "import sys\nfrom pathlib import Path\n"
                "assert sys.version_info[:2] == (3, 12), sys.version\n"
                "assert sys.argv[1:] == ['--verify', 'evidence/core-scene/fixture']\n"
                "assert Path('marker').read_text().strip() == 'changed-step'\n"
                "print('verified fixture')\n"
            ),
        },
        base,
    )
    revision(tmp_path, {"README.md": "wrong revision"}, target)
    return subprocess.run(["bash", SCRIPT, target, tmp_path], capture_output=True, text=True)


def test_clean_seat(tmp_path):
    result = run(tmp_path, SECTION)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines().count("true") == 1
    assert result.stdout.splitlines().count("false") == 1
    assert result.stdout.splitlines().count(git(tmp_path, "rev-parse", "HEAD^")) == 2
    assert result.stdout.splitlines().count("1") == 1
    assert result.stdout.splitlines().count("2") == 1
    assert result.stdout.splitlines().count("verified fixture") == 2
    assert result.stdout.count("echo changed-step") == 2


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("https://github.com/StephenSook/say-uncheese", "."),
        ("echo changed-step", "false\necho changed-step"),
        ("scene/fixture", "scene/other"),
        ("## Check it yourself", "## Changed"),
        ("\n```sh\npython3", "\n```other\npython3"),
    ],
)
def test_bad_readme(tmp_path, old, new):
    result = run(tmp_path, SECTION.replace(old, new))
    assert result.returncode != 0
    assert "FAIL" in result.stdout + result.stderr
    assert "verified fixture" not in result.stdout


@pytest.mark.parametrize("value", ["HEAD", "a" * 39, "g" * 40, "a" * 41])
def test_requires_full_sha(tmp_path, value):
    result = subprocess.run(["bash", SCRIPT, value, tmp_path], capture_output=True, text=True)
    assert result.returncode == 2
    assert "40-hex" in result.stderr


def test_clean_seat_job():
    ci = yaml.safe_load(Path(".github/workflows/ci.yml").read_text())
    job = ci["jobs"]["clean-seat"]
    assert "if" not in job
    checkout = job["steps"][0]["with"]
    assert checkout["ref"] == "${{ github.event.pull_request.head.sha || github.sha }}"
    assert checkout["fetch-depth"] == 0
    assert job["timeout-minutes"] > 0
    command = 'bash scripts/clean_seat.sh "$(git rev-parse HEAD)" .'
    assert job["steps"][-1]["run"] == command
    assert command in subprocess.check_output(["make", "-n", "ci-local"], text=True).splitlines()


@pytest.mark.parametrize("change", ["untracked", "modified", "staged"])
def test_ci_local_rejects_uncommitted_changes(tmp_path, change):
    git(tmp_path, "init", "-q", "-b", "main")
    revision(tmp_path, {"Makefile": Path("Makefile").read_text(), "file": "old"})
    (tmp_path / ("extra" if change == "untracked" else "file")).write_text("new")
    if change == "staged":
        git(tmp_path, "add", "file")
    result = subprocess.run(["make", "ci-local"], cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode != 0
    assert "uncommitted changes" in result.stderr
