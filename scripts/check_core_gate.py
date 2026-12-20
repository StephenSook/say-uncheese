"""RP16: no design, art, mobile or Rust-port file reaches main before the core scene is proven.

The core scene is one uncut run of the take-back through the product route. Until
`evidence/core-scene/GATE.json` says PASS and its run folder verifies with
`eval/core_scene.py --verify`, a change that adds or edits a gated path fails.

usage:
    python3 -I scripts/check_core_gate.py --base <git ref>   # gate the changes to HEAD
    python3 -I scripts/check_core_gate.py                     # report whether the gate is open
    python3 -I scripts/check_core_gate.py --selftest
"""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

GATED = ("web/src/c/", "web/src/base/", "design/", "art/", "ios/", "android/", "crates/")
GATE = Path("evidence/core-scene/GATE.json")
VERIFIER = Path("eval/core_scene.py")
CHAIN = Path("verify_evidence.py")  # the verifier loads this module
# Every run names the bytes of these files, so the verifier reads them too.
INPUTS = (
    Path("services/guard/guard.py"),
    Path("services/ledger/ledger.py"),
    Path("services/ledger/receipt.py"),
    Path("services/renderer_py/render.py"),
)
# ci.yml runs this gate. Platform workflows (ios.yml, android.yml) ship with their own code.
GATE_FILES = {
    "scripts/core_gate.sh",
    "scripts/check_core_gate.py",
    str(VERIFIER),
    str(CHAIN),
    ".github/workflows/ci.yml",
}
GATE_DIRS = ("evidence/core-scene/",)


def gated(paths: list[str]) -> list[str]:
    return sorted(p for p in paths if p.startswith(GATED))


def copy_files(repo: Path, base: str, root: Path, *paths: Path) -> None:
    """Read regular files by object ID. Never follow links into the checkout."""
    entries = subprocess.check_output(["git", "ls-tree", "-rz", base, "--", *paths], cwd=repo)
    for entry in entries.split(b"\0"):
        if not entry:
            continue
        meta, name = entry.split(b"\t", 1)
        mode, _, oid = meta.split()
        path = root / os.fsdecode(name)
        if mode not in (b"100644", b"100755") or not path.resolve().is_relative_to(root):
            raise SystemExit(f"core gate: invalid proof file {name!r}")
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            subprocess.run(["git", "cat-file", "blob", oid], cwd=repo, stdout=stream, check=True)


def gate_problem(repo: Path, base: str | None, root: Path) -> str | None:
    """None when the gate is open, else the reason it is closed."""
    if base is not None:
        copy_files(repo, base, root, GATE)
    try:
        gate = json.loads((root / GATE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return f"{GATE} does not exist yet: the core scene has not passed."
    except (OSError, ValueError) as error:
        return f"{GATE} is unreadable ({error})."
    if not isinstance(gate, dict) or gate.get("status") != "PASS":
        return f"{GATE} does not say PASS."
    run = gate.get("run")
    if not isinstance(run, str) or not run or "/" in run or run.startswith("."):
        return f"{GATE} must name its run folder (one folder name under evidence/core-scene/)."
    if base is not None:
        copy_files(repo, base, root, GATE.parent / run, VERIFIER, CHAIN, *INPUTS)
    folder = root / GATE.parent / run
    if not folder.is_dir():
        return f"The run folder {folder.relative_to(root)} named by {GATE} does not exist."
    verifier = root / VERIFIER
    if not verifier.is_file():
        return "eval/core_scene.py does not exist, so the run cannot be verified."
    checked = subprocess.run(
        [sys.executable, "-B", "-I", str(verifier), "--verify", str(folder)],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=600,
    )
    if checked.returncode != 0:
        tail = (checked.stderr or checked.stdout).strip().splitlines()[-1:] or ["no output"]
        return f"eval/core_scene.py --verify failed on {folder.relative_to(root)}: {tail[0]}"
    return None


def changed(repo: Path, base: str) -> list[str]:
    # A rewritten push can remove paths that were absent at the merge base.
    span = f"{base}..HEAD" if os.environ.get("EVENT") == "push" else f"{base}...HEAD"
    out = subprocess.run(
        ["git", "diff", "-z", "--name-only", "--no-renames", span, "--"],
        cwd=repo,
        capture_output=True,
    )
    if out.returncode != 0:
        raise SystemExit(f"git diff against {base} failed: {os.fsdecode(out.stderr).strip()}")
    return [os.fsdecode(path) for path in out.stdout.split(b"\0") if path]


def check(repo: Path, base: str | None) -> int:
    if base is None:
        problem = gate_problem(repo, None, repo)
        print("core gate: OPEN" if problem is None else f"core gate: CLOSED. {problem}")
        return 0 if problem is None else 1
    paths = changed(repo, base)
    held = gated(paths)
    print(f"core gate: {len(paths)} changed paths, {len(held)} gated")
    if not held:
        return 0
    controls = [p for p in paths if p in GATE_FILES or p.startswith(GATE_DIRS)]
    if controls:
        print("core gate: change gate files and gated paths separately", file=sys.stderr)
        for path in controls:
            print(f"  gate file: {path!r}", file=sys.stderr)
        for path in held:
            print(f"  gated: {path!r}", file=sys.stderr)
        return 1
    with tempfile.TemporaryDirectory() as tmp:
        problem = gate_problem(repo, base, Path(tmp).resolve())
    if problem is not None:
        print(f"core gate: CLOSED. {problem}", file=sys.stderr)
        for path in held[:20]:
            print(f"  gated: {path!r}", file=sys.stderr)
        return 1
    return 0


def selftest() -> int:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }

    def git(root, *args):
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, env=env)

    def commit(root, files):
        for name, text in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        git(root, "add", "-A")
        git(root, "commit", "-q", "-m", "change")

    passing = "import sys\nsys.exit(0)\n"
    failing = "import sys\nsys.exit('missing fact')\n"
    gate = json.dumps({"status": "PASS", "run": "run1"})
    cases = [
        ("an ungated change passes with the gate closed", {"services/x.py": "x = 1\n"}, {}, 0),
        ("a gated change fails with no gate file", {"ios/App.swift": "//\n"}, {}, 1),
        (
            "a gated change fails when the gate says FAIL",
            {"design/t.json": "{}\n"},
            {
                str(GATE): json.dumps({"status": "FAIL", "run": "run1"}),
                "evidence/core-scene/run1/x": "1",
                "eval/core_scene.py": passing,
            },
            1,
        ),
        (
            "a gated change fails when the run folder is missing",
            {"android/a.kt": "//\n"},
            {str(GATE): gate, "eval/core_scene.py": passing},
            1,
        ),
        (
            "a gated change fails when the run does not verify",
            {"web/src/c/a.ts": "//\n"},
            {str(GATE): gate, "evidence/core-scene/run1/x": "1", "eval/core_scene.py": failing},
            1,
        ),
        (
            "a gated change passes once the run verifies",
            {"crates/a/lib.rs": "//\n"},
            {str(GATE): gate, "evidence/core-scene/run1/x": "1", "eval/core_scene.py": passing},
            0,
        ),
    ]
    bad = 0
    for name, change, setup, want in cases:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            git(root, "init", "-q", "-b", "main")
            commit(root, {"README.md": "base\n", **setup})
            git(root, "checkout", "-q", "-b", "work")
            commit(root, change)
            got = check(root, "main")
        ok = got == want
        bad += not ok
        print(f"{'ok  ' if ok else 'FAIL'} {name} (exit {got}, want {want})")
    print(f"selftest: {len(cases) - bad} of {len(cases)} passed")
    return 1 if bad else 0


def main(argv: list[str]) -> int:
    if "--selftest" in argv:
        return selftest()
    base = argv[argv.index("--base") + 1] if "--base" in argv else None
    return check(Path.cwd(), base)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
