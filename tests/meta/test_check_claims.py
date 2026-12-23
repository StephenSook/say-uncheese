"""check_claims fails on each planted claim, fact and deploy defect, and passes a clean tree."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "check_claims.py"

C01 = (
    "| C01 | WIRED | Helpers run in OpenShell | `src/run.py` "
    "| `src/run.py::def run_helper` | `tests/test_run.py` |"
)

CLAIMS = f"""# Claims

## Claims

| id | status | claim | files | evidence | proof |
|---|---|---|---|---|---|
{C01}
| C02 | PLANNED | Requesty serves the model | `src/route.py` | | |

## Terms

| term | claims |
|---|---|
| OpenShell | C01 |
| Requesty | C02 |

## Never claimed

| pattern | why |
|---|---|
| `\\bdelivered\\b` | released is not delivered |
| `can(?:not\\|'t) come back` | only tested paths |
"""

FACTS = """# Facts

## Facts

| id | value | tag | source | at | note |
|---|---|---|---|---|---|
| F01 | 42 | MEASURED | `evidence/run.json` | `/count` | a measured count |
| F02 | about 100 | ESTIMATE | method: Round 1 curve | | an estimate |
"""


def tree(tmp: Path, **overrides) -> Path:
    files = {
        "CLAIMS.md": CLAIMS,
        "FACTS.md": FACTS,
        "claims/surfaces.txt": "README.md\ndocs/*.md\n",
        "README.md": "# Demo\n\nHelpers run in OpenShell.\n",
        "src/run.py": "def run_helper():\n    return 1\n",
        "tests/test_run.py": "def test_run():\n    pass\n",
        "evidence/run.json": json.dumps({"count": 42}),
        "deploy/app.service": "[Service]\nEnvironment=SAY_UNCHEESE_ENVIRONMENT=live\n",
    }
    files.update(overrides)
    for name, text in files.items():
        if text is None:
            continue
        path = tmp / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return tmp


def run(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), "--root", str(root), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def test_a_clean_tree_passes_both_ways(tmp_path):
    result = run(tree(tmp_path), "--all-surfaces")
    assert result.returncode == 0, result.stderr
    assert "2 claims (1 wired), 1 surfaces, 0 problems" in result.stdout


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ('package app.requesty.ui\n\nconst val TITLE = "Cards"\n', 0),
        ('package app.requesty.ui\n\nconst val TITLE = "Requesty cards"\n', 1),
        ('const val TITLE = "Cards"\npackage app.requesty.ui\n', 1),
    ],
)
def test_only_the_package_line_of_a_kotlin_file_is_skipped(tmp_path, text, code):
    words = tmp_path / "Words.kt"
    words.write_text(text, encoding="utf-8")
    result = run(tree(tmp_path / "repo"), "--surface", str(words))
    assert result.returncode == code, result.stdout + result.stderr


@pytest.mark.parametrize(
    ("name", "overrides", "args", "needle"),
    [
        ("orphan file", {"src/run.py": None}, (), "orphan, file src/run.py"),
        ("orphan evidence", {"src/run.py": "x = 1\n"}, (), "orphan, 'def run_helper'"),
        ("missing proof", {"tests/test_run.py": None}, (), "proof tests/test_run.py"),
        (
            "planned term on a surface",
            {"README.md": "Models come from Requesty.\n"},
            ("--all-surfaces",),
            "names 'Requesty' but no WIRED claim",
        ),
        (
            "never-claimed phrase",
            {"README.md": "Your card was delivered.\n"},
            ("--all-surfaces",),
            "never claimed",
        ),
        (
            "escaped pipe pattern",
            {"README.md": "It can't come back.\n"},
            ("--all-surfaces",),
            "never claimed",
        ),
        (
            "mock environment",
            {"deploy/app.service": "Environment=SAY_UNCHEESE_ENVIRONMENT=scripted\n"},
            (),
            "the environment switch must be live",
        ),
        (
            "scripted helper switch",
            {"deploy/app.service": "Environment=USE_SCRIPTED_HELPER=1\n"},
            (),
            "a mock, scripted or fake switch",
        ),
        ("no deploy files", {"deploy/app.service": None}, (), "walked no deploy config"),
        ("fact differs", {"evidence/run.json": json.dumps({"count": 41})}, (), "says 42"),
        (
            "fact with a bad tag",
            {"FACTS.md": FACTS.replace("| ESTIMATE |", "| GUESS |")},
            (),
            "tag 'GUESS'",
        ),
        (
            "duplicate claim id",
            {"CLAIMS.md": CLAIMS.replace("| C02 | PLANNED", "| C01 | PLANNED")},
            (),
            "duplicate claim id",
        ),
        (
            "surfaces match nothing",
            {"claims/surfaces.txt": "nothing-here.md\n"},
            ("--all-surfaces",),
            "matched no file",
        ),
    ],
)
def test_each_planted_defect_fails(tmp_path, name, overrides, args, needle):
    result = run(tree(tmp_path, **overrides), *args)
    assert result.returncode == 1, f"{name}: {result.stdout}{result.stderr}"
    assert needle in result.stderr, f"{name}: {result.stderr}"


COMMAND = "`python3 -I -B -m pytest tests/test_run.py {second}`"


@pytest.mark.parametrize(
    ("second", "code"),
    [
        ("tests/test_run.py", 0),
        ("tests/test_gone.py", 1),
        # The equals form names a path too (Greptile on #193, scripts/check_claims.py:117).
        ("--rootdir=tests/test_run.py", 0),
        ("--rootdir=tests/test_gone.py", 1),
        ("--source=https://example.com/a/b", 0),
        ("PYTHONHASHSEED=0", 0),
    ],
)
def test_every_path_in_a_proof_command_must_exist(tmp_path, second, code):
    claims = CLAIMS.replace("`tests/test_run.py` |", COMMAND.format(second=second) + " |")
    assert claims != CLAIMS
    result = run(tree(tmp_path, **{"CLAIMS.md": claims}))
    assert result.returncode == code, result.stdout + result.stderr
    assert ("proof tests/test_gone.py does not exist" in result.stderr) == bool(code)


@pytest.mark.parametrize("source", ["evidence/run.json", "src/run.py"])
def test_measured_pointer_required_for_json(tmp_path, source):
    facts = FACTS.replace("evidence/run.json", source).replace("`/count`", "")
    result = run(tree(tmp_path, **{"FACTS.md": facts}))
    if source.endswith(".json"):
        assert result.returncode == 1
        assert "F01: missing JSON pointer" in result.stderr
    else:
        assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("Gated: `requesty/`, `web/requesty/`.", 0),
        ("Gated: `requesty/`. Models come from Requesty.", 1),
        ("Run `requesty` first.", 1),
        ("See `requesty/client.py`.", 1),
        ("It is in requesty/ now.", 1),
    ],
)
def test_only_a_folder_name_in_code_is_no_claim(tmp_path, text, code):
    root = tree(tmp_path / "repo")
    post = tmp_path / "post.md"
    post.write_text(text, encoding="utf-8")
    assert run(root, "--surface", str(post)).returncode == code


def test_lowercase_product_on_an_extra_surface(tmp_path):
    root = tree(tmp_path / "repo")
    post = tmp_path / "post.md"
    post.write_text("Models come from requesty.", encoding="utf-8")
    result = run(root, "--surface", str(post))
    assert result.returncode == 1
    assert "names 'Requesty' but no WIRED claim" in result.stderr


def test_an_extra_surface_outside_the_repo_is_checked(tmp_path):
    root = tree(tmp_path / "repo")
    post = tmp_path / "post.md"
    post.write_text("Every card was delivered.\n", encoding="utf-8")
    result = run(root, "--surface", str(post))
    assert result.returncode == 1
    assert "post.md" in result.stderr and "never claimed" in result.stderr


def test_the_real_repository_passes_both_ways():
    result = subprocess.run(
        [sys.executable, "-I", str(SCRIPT), "--all-surfaces"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
