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
    revision(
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
    return subprocess.run(["bash", SCRIPT, tmp_path.as_uri()], capture_output=True, text=True)


def test_clean_seat(tmp_path):
    result = run(tmp_path, SECTION)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines().count("true") == 1
    assert result.stdout.splitlines().count("false") == 1
    assert result.stdout.splitlines().count("verified fixture") == 2
    assert result.stdout.count("echo changed-step") == 2


@pytest.mark.parametrize(
    ("old", "new"),
    [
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


def test_clean_seat_job():
    ci = yaml.safe_load(Path(".github/workflows/ci.yml").read_text())
    job = ci["jobs"]["clean-seat"]
    assert "github.event_name == 'push'" in job["if"]
    assert "refs/heads/main" in job["if"]
    assert job["timeout-minutes"] > 0
    assert job["steps"][-1]["run"] == "bash scripts/clean_seat.sh"
