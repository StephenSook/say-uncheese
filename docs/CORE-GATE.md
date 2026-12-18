# Core gate

The gate holds design and app changes until the core scene passes on main.

## Pull requests

For a PR into `main`, start the shell wrapper from a trusted copy of
`scripts/core_gate.sh` with the checkout as the working directory. A workflow
that runs the PR's own wrapper lets the PR skip the check.

The wrapper resolves `origin/main` once and runs its copy of
`scripts/check_core_gate.py`. That checker compares the merge base with
`HEAD`. It counts both ends of a rename and includes deletions.

Keep these groups in separate PRs, even after the gate opens.

| Group | Paths |
| --- | --- |
| Gated work | `web/src/c/`, `web/src/base/`, `design/`, `art/`, `ios/`, `android/`, `crates/` |
| Gate files | `scripts/core_gate.sh`, `scripts/check_core_gate.py`, `eval/core_scene.py`, everything under `evidence/core-scene/` and `.github/workflows/` |

A PR with only gate files passes this check. Review the proof before merging it.
For gated work, the checker reads `evidence/core-scene/GATE.json` from the
same main commit. Its status must be `PASS`. The checker copies the named
run folder and `eval/core_scene.py` from that commit into a temporary directory.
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
