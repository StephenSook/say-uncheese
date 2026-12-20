# Core gate

The gate holds design and app changes until the core scene passes on main.

## Pull requests

For a PR into `main`, CI runs `scripts/core_gate.sh` from the checkout. The
wrapper runs the checker from `origin/main`, never the PR's copy.

What this guards against: a PR that changes the gate or its proof by mistake
while it adds gated work. It does not stop a hostile PR, because a pull request
runs its own workflow file and can change it. Only the repository owner merges,
so a hostile PR still needs a human to accept it.

The wrapper resolves `origin/main` once and runs its copy of
`scripts/check_core_gate.py`. That checker compares the merge base with
`HEAD`. It counts both ends of a rename and includes deletions.

Keep these groups in separate PRs, even after the gate opens.

| Group | Paths |
| --- | --- |
| Gated work | `web/src/c/`, `web/src/base/`, `design/`, `art/`, `ios/`, `android/`, `crates/` |
| Gate files | `scripts/core_gate.sh`, `scripts/check_core_gate.py`, `eval/core_scene.py`, `verify_evidence.py`, `.github/workflows/ci.yml` (it runs the gate), everything under `evidence/core-scene/` |

A PR with only gate files passes this check. Review the proof before merging it.
For gated work, the checker reads `evidence/core-scene/GATE.json` from the
same main commit. Its status must be `PASS`. The checker copies the named
run folder, `eval/core_scene.py`, `verify_evidence.py` and the four code files that
each run names from that commit into a temporary directory. If one of those code files
changes after the run, the run is stale and the gate closes until a new run is recorded.
It runs the verifier there with `--verify` and requires success.

A stacked PR into a design branch exits successfully and prints
`base is design, not main: gate not applied` for a branch named `design`.
The gate checks the combined changes when the stack targets `main`.

## Pushes and local checks

Pass the push event's previous commit ID through the `BEFORE` environment
variable. The gate compares that commit directly with `HEAD`, including changes
from earlier commits in the push. The same separation and proof checks apply.

If `BEFORE` is missing or empty, only a merge can use its first parent instead.
A root commit, missing history, or an invalid or all-zero ID fails the check.
Unknown events fail too.

Run `bash scripts/core_gate.sh` from the repo with `EVENT` unset for a local
check. It uses the local checker and compares committed work with `origin/main`.
