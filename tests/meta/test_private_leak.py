"""check_private_leak goes red on a planted string (even untracked) and refuses to run blind."""

import shutil
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_private_leak.py"


def repo(tmp_path):
    r = tmp_path / "repo"
    (r / "scripts").mkdir(parents=True)
    shutil.copy(SCRIPT, r / "scripts" / "check_private_leak.py")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=r, check=True)
    for i in range(3):
        (r / f"f{i}.md").write_text("clean text\n")
    deny = tmp_path / "deny.txt"
    deny.write_text("# test list\nalpha secret\nbeta\ngamma\ndelta\nepsilon\n")
    return r, deny


def run(r, deny):
    return subprocess.run(
        [sys.executable, "-I", "scripts/check_private_leak.py"],
        cwd=r,
        env={"SAY_UNCHEESE_DENY": str(deny), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
    )


def test_green_on_clean_tree(tmp_path):
    r, deny = repo(tmp_path)
    assert run(r, deny).returncode == 0


def test_red_on_planted_untracked_file(tmp_path):
    r, deny = repo(tmp_path)
    (r / "notes.md").write_text("we talked about Alpha Secret here\n")
    result = run(r, deny)
    assert result.returncode == 1
    assert "notes.md:1" in result.stderr
    assert "alpha" not in result.stderr.lower()


def test_refuses_without_deny_list(tmp_path):
    r, _ = repo(tmp_path)
    assert run(r, tmp_path / "missing.txt").returncode != 0


def test_escaped_hash_entry_is_a_string_not_a_comment(tmp_path):
    # A list line "\#a1b2c3" means the literal "#a1b2c3"; a plain "#..." line stays a comment.
    r, deny = repo(tmp_path)
    deny.write_text(deny.read_text() + "\\#a1b2c3\n# ignored comment #abcdef\n")
    (r / "style.css").write_text("a { color: #A1B2C3; }\nb { color: #abcdef; }\n")
    result = run(r, deny)
    assert result.returncode == 1
    assert "style.css:1" in result.stderr
    assert "style.css:2" not in result.stderr
    assert "a1b2c3" not in result.stderr.lower()
