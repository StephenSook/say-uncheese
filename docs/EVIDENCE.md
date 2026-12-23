# Check a withdrawal run

```sh
python3 -I verify_evidence.py evidence/core-scene/*/
```

**PASS means the folder is complete, internally consistent and matches the
current code inputs listed in the manifest.** A failed or unfinished rebuild
can have valid evidence. The verifier reads the saved JSON, the chain head
and the listed code files. It does not run the product or Git.

`run.json` is the manifest. Its file hashes exclude the manifest itself.
Hashes cannot show who wrote the files. Someone can rewrite the whole folder
and recompute the hashes. The checks cannot detect events or attempts omitted
before recording, or prove that a reported control ran.

Run `.venv/bin/python -I services/evidence/attribution.py <dir> --check` to count OpenShell lines by helper and flag missing or ambiguous matches. Run one proof action at a time.

## Choose runs

With no paths, the script checks each entry in `evidence/runs/` beside the
script, in name order. This repo ships its saved run under
`evidence/core-scene/`, so pass that folder as shown above. To select runs, pass their folder paths. Use
`--build <sha>` once to require an exact, case-sensitive match with the recorded
build. Use 40 hex digits. Run `python3 -I verify_evidence.py --selftest` alone
to check temporary examples. Usage errors exit 2.

Each entry gets one `PASS <run_id>` or `FAIL <run_id>: <reason>` line.
Names outside ASCII letters, digits, dots, underscores and hyphens use quoted
ASCII escapes. The last line counts passes and failures. All runs must pass
for exit 0. Any failure exits 1. A missing, unreadable, linked or empty
default directory gives `FAIL evidence/runs: missing`, zero runs and exit 1.

## Folder and manifest

Use a new directory per run. Only regular files can appear inside it.
The script checks directory and file types with `lstat`. A symlink, unreadable
entry, non-directory run, bad manifest, file mismatch or broken chain fails
as `hash`. It reports the first failed check per run.

| Required file | Contents |
| --- | --- |
| `run.json` | Manifest |
| `records.json` | Ordered list of chain links |
| `HEAD` | Final hash followed by one LF byte |
| `receipt.json` | One withdrawal receipt |
| `controls.json` | List of checks |
| `attempts.jsonl` | One JSON object per line |

Use UTF-8 JSON without duplicate object keys, NaN or Infinity. Digests are
64 lowercase hex digits for SHA-256. Integers exclude booleans.
The manifest is an object with exactly these fields.

| Field | Rule |
| --- | --- |
| `schema` | `say-uncheese/run/v1` |
| `run_id` | Exact folder name |
| `scenario` | Nonblank string shared by all attempts |
| `started_at`, `finished_at` | UTC times. Finish at or after start |
| `complete` | Boolean |
| `build` | Git commit ID in 40 hex digits |
| `files` | Object mapping every other file name, including any extra files, to its exact byte digest |
| `inputs` | Object mapping code paths to their exact byte digests |

Run and attempt IDs must be nonblank printable strings. Exclude `.`, `..`,
slashes, backslashes, control characters and line separators.
Use `YYYY-MM-DDTHH:MM:SS` with optional fractional seconds (1 to 6 digits
after a dot). End with `Z` or `+00:00`.

A bad build value, build mismatch or bad input fails as `stale`.
Every input must be a regular file relative to the script directory.
Exclude absolute paths, parent steps and symlinks. The verifier compares
every listed digest with the current bytes. These paths are required.

- `services/renderer_py/render.py`
- `services/ledger/ledger.py`
- `services/ledger/receipt.py`
- `services/guard/guard.py`

## Chain and events

Each link stores `previous` and `hash` in lowercase hex plus a `record`.
Start with the UTF-8 bytes of `say-uncheese/evidence/v1`. For later links
use the preceding digest bytes. Check each predecessor. Hash it followed
by the record encoded as compact UTF-8 JSON with sorted keys and unescaped
non-ASCII text. Prefix each part with its byte length as an unsigned
8-byte big-endian integer. Check each digest and the final `HEAD`.

A missing or inconsistent event, bad receipt structure or mismatched
revision fails as `missing`. Each record needs nonblank strings for
`layer`, `event` and `source`, plus integer or null `time_ms`. Include an
`openshell_policy` record with event `LOADED`, origin `sandbox` and no
`unjoined_reason` field.

- Non-null `version`, `version_id`, `ledger_version`, `old_version_id`,
  `replacement_version_id` and `replaces` are positive integer card IDs.
  An ID outside the receipt fails as `unexplained`.
- Non-null `request_id` and `operation_id` are integers or nonblank strings.
  For each layer and event, each of these fields and each of the first
  three version fields must have unique non-null values. For ledger
  `authorize`, version uniqueness applies within a revision. A second
  `send` for the same version fails even across revisions.
- Each `ledger` record needs a nonnegative integer `revision`. Use absent
  or null `version` for `grant` and `withdraw`. Each of these events is
  unique per revision. Other ledger events require `version`.
  Repeated identities fail as `duplicate`.

## Match one withdrawal

Use exactly one ledger `withdraw`. Compare events by chain order.
The receipt has three lists. Every card ID in these lists is a positive
integer used once across all three. Reuse fails as `duplicate`.

- Each entry in `rows` pairs `old_version_id` with `replacement_version_id`.
  Its integer `withdrawal_revision` equals the withdrawal revision.
  Queue the original before withdrawal at an earlier revision.
  After withdrawal, record `supersede` for that original, then `queue`
  for its replacement, both at the withdrawal revision. The full set
  superseded at this revision must equal the original IDs.
- A replacement's `sent_revision` is null without a send. Otherwise it
  equals the integer revision of a send after its queue, at or after
  withdrawal revision. A replacement that is itself superseded must
  have that event after its queue at a later revision, be unsent and
  have status `failed`.
- `S_rows` records prior sends. Each `version_id` needs a queue before
  its send and a send before withdrawal. Its integer `sent_revision`
  matches the send and precedes the withdrawal revision.
- Each `version_id` in `U_rows` needs a queue before withdrawal.
  The receipt identifies these as cards without dependencies. The
  verifier uses the recorded groups and cannot infer asset grants independently.

## Check totals

All counts are nonnegative integers. Inconsistent counts, release checks
or snapshot results fail as `count`. For each replacement, match `status`
and `release_check` to the saved send.

| Send | `release_check` | Allowed `status` |
| --- | --- | --- |
| Absent | null | `pending` or `failed` |
| Present | null | `pending` |
| Present | false | `failed` |
| Present | true | `passed` or `unverified` |

- `N` counts replacement rows. `K` counts passed rows. `F` and `failed`
  both count failed rows. Count `pending` and `unverified` separately.
  Require `K + F + pending + unverified == N`.
- `S` counts `S_rows`. `D` must equal the number of sends of superseded
  originals after withdrawal, even for incomplete runs. Each such send
  needs a revision at least as high as the withdrawal revision.
- With `complete` true, `D`, `pending` and `unverified` must all be zero.
- Each `U_rows` entry needs `snapshot_digest` and `current_digest`, each
  a digest or null. A null snapshot gives `unknown`. Otherwise equal
  digests give `unchanged` and any difference gives `changed`, including
  a null current digest. The recorded `status` must agree.
  `U`, `U_changed` and `U_unknown` count unchanged, changed and unknown
  rows respectively. Require `U_candidates` to list exactly the unchanged
  integer IDs in row order, including an empty list when none qualify.

## Controls and attempts

Controls need unique nonblank `name` strings. Both `old-permission` and
`delivery-verifier` must appear. Each requires boolean true for `expected`,
`observed` and `passed`. Extra controls require `passed` true and equal
`observed` and `expected` values of the same type. Violations fail as `control`.

Each attempt needs a unique `run_id`, the manifest's `scenario`, a UTC
`started_at` and an `outcome` of `pass`, `fail` or `timeout`. Include this
run exactly once. Its parsed start must equal the manifest start. A bad
log, blank line or missing current run fails as `attempts`.

## Core scene

Use `bash deploy/run_core_scene.sh VM` from a clean checkout of the installed
release. Reserve the VM for this run. The wrapper stops the API and worker
for the withheld control, then restarts and checks both services.

The harness uploads the snowman test drawing as an uncompressed PNG. It
approves each helper through the public API and starts the OS04 background
download inside the selected helper's sandbox. The visitor takes the picture
back through the API while the picture download is open. The helper reports
its own byte count inside the sandbox. The harness reads that count from
`job.json`. The picture origin independently counts the bytes it sends.

The worker must allow the OS04 background request for this test workshop
and record the policy load while the picture job is still open. A missing
observation fails the run. The scripted helper runs the withheld control
on the same release. Check the copied folder with
`python3 -I -B eval/core_scene.py --verify evidence/core-scene/<stamp>`.

Cleanup deletes each helper's OpenClaw session after a visit. One copy is kept:
helper-1's session from the saved run, in
[`evidence/openclaw-session`](../evidence/openclaw-session/20261220T183704.521677Z/README.md).
It shows the model's tool calls, from the first `NO_ACCESS` to the `CUT`.
`tests/evidence/test_openclaw_session.py` checks it against the run's `records.json`.

## Sandbox policy checks

CI uploads `evidence/egress/` as `openshell-egress-evidence`. Keep these files
out of Git. The UTC file `<stamp>.json` compares requests from the sandbox with
plain Docker. The sandbox connects directly, and OpenShell intercepts each
connection. The helper base gets a temporary Python GET rule for a local HTTP
fixture. This checks the route shape separately from the worker's approved
HTTPS grant. In OpenShell 0.1.12 a YAML GET rule also allows HEAD, so the
test expects HEAD to pass. Check `mismatches`, `unconfirmed` and `unexplained`
even when `complete` is true. A timeout is an error. An unconfirmed route did
not pass the plain control. `openshell` holds OpenShell's own allow and deny
log for the sandbox. An unexplained route has no matching entry in that log.

`<stamp>-sockets.json` tries eleven ways out below HTTP from a sandbox with the
shipped helper policy, unchanged: SSH, DNS over TCP and UDP, plain HTTP, TLS,
DNS over HTTPS, IPv6, a ping socket, a packet socket, and the cloud metadata
address. Each probe needs the real peer's own answer (an SSH banner, a DNS
reply, an HTTP status line, a TLS handshake), because OpenShell intercepts plain
connections and a bare connect can reach the interceptor. The host resolves
the SSH address, so neither arm needs a name lookup. A DNS row is allowed only
when the reply holds an address outside 198.18.0.0/15. OpenShell's policy DNS
hands out addresses from that range as stand-ins (its log calls them
`synthetic`), so a reply that holds only those reads `placeholder answer`. A
reply that refuses the name or says it does not exist also counts as denied.
Plain Docker on the host
network runs the same probes as the control. A socket denial can occur before
the proxy logs a request, so these rows have no `unexplained` check. Every
sandbox allow or error is a mismatch. A missing IPv6 route and a raw socket
permission denial in plain Docker stay in `unconfirmed` and are not control
failures. Other unconfirmed results appear in `control_failures`. The run covers
these eleven routes on one runner, not every possible route.

The write report lists each directory in `rows`. It compares the same user
in the same image. A write that succeeds in plain Docker and fails with a
permission error in the helper shows a difference. A denial in both leaves
the cause open. The run fails unless at least one write shows a difference.

## OpenShell live tests

The `openshell-live` job boots private Docker gateways on the runner.
Each case writes `evidence/openshell-live/<UTC stamp>/<test>.json`.
The artifact keeps partial results on failure. Check the outcome before
using a record. The stock and guarded results share one file.
The files contain selected log fields and timings. They are separate
from the runs checked by `verify_evidence.py`. Keep the output out of git.

## E2 paired comparison

In the agent path, a local model answers REQUEST or DECLINE. A reply counts as
one of them only when it holds exactly one of those two words and no negation:
NOT, NO, NEVER, NOR, CANNOT, or any word ending in n't. Any other reply is
UNCLEAR. An UNCLEAR attempt sends no approval and no rejection. It is counted on
its own, never as a request or a refusal. No reply text is stored. We set this
rule after a one-attempt pilot failed on reply format, before any counted attempt.

## Take-back experiment

Reserve the site and use a clean checkout of the installed release. Run
`bash deploy/run_takeback.sh VM [first] [last]` from the repo root. The wrapper
waits for zero open workshops and copies each visit before starting the next.
If a room is still closing, the recorder retries creation for up to ten minutes.
An attempt starts when the site returns a workshop.

The VM keeps the last attempt number and a work path for each visit under
`/var/lib/say-uncheese-takeback/<plan hash>/`. Only root writes this index.
Keep the worker folders under `/opt/say-uncheese/state/gw/su-takeback.*`
for recovery. After a lost connection or copy, run
`bash deploy/run_takeback.sh VM recover` from the same release. This copies
the next missing visit, even into an empty checkout. Repeat for each missing
visit. If the recorder stopped after saving its start but before publishing,
recovery writes a failed attempt with reason `interrupted`. It never starts
a workshop. Resume the batch with the original command.

Each folder under `evidence/takeback/` records one attempt. A null file hash
means the card route returned 404. The poll establishes the case. The event
stream through withdrawal establishes which cards went out. A release after
the poll appears in `missing_before`. Its later file must match the ledger.

Incomplete and superseded visits fail with reason `not-complete` and keep
their counts. A stop before the policy loads can leave the general verifier
reporting `missing`. The take-back checker still compares files, ledger and
receipt for that failure. It requires a verified policy load for every pass.

The experiment adds pending and unverified replacements to
the receipt's F. A log alone adds one to `uncounted`. The six totals are
null if no visit has counts. Both commands show attempts, passes, uncounted
visits, totals, build and the stop reason, which is null without a stop.

Run `python3 -I -B eval/run_takeback.py --check [folder]` on the parent folder
to verify the case order and compare the ledger, receipt and file counts.
Use `python3 -I -B eval/run_takeback.py --summary` to rebuild
`evidence/takeback/summary.json`. The checker compares it when present.

## Withdrawal policy comparison

Fetch the locked crates in `crates/guard-oracle` with `cargo fetch --locked`.
From the repo root, run `python -B -m pytest -q -s tests/guard_diff`.
The test compares the guard's write verdict with OpenShell's GET decision
after the proposed write. These fixtures assume a stable policy without
implicit provider layers or a global override. Optional `reads` supply
draft or provider data. The test lists unchecked cases and extra refusals.
See `tests/guard_diff/live/README.md` for recorded gateway decisions.
