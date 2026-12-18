# Check a withdrawal run

Run this command from the checkout that produced the evidence. It needs only Python.

```sh
python3 -I verify_evidence.py
```

The command checks every folder in `evidence/runs/`. It fails if it finds none.
To check selected runs, add their folder paths. Add `--build <sha>` to require a
specific commit. Each folder gets `PASS <run_id>` or `FAIL <run_id>: <reason>`.
The last line counts the results. Any failure gives a nonzero exit code.

A pass means the saved evidence agrees with the receipt and the current code.
A failed rebuild can have valid evidence. Hashes alone cannot prove who wrote
the files or reveal an attempt omitted before recording.

## One folder per run

Write a new `evidence/runs/<run_id>/` for each run. Never reuse a folder.
Remove private data before writing. Use UTF-8 and SHA-256 in hex.

| File | Contents |
| --- | --- |
| `run.json` | Run details and file hashes |
| `records.json` | Ordered list of links from `build_chain()` |
| `HEAD` | Last link's hash, 64 hex digits followed by one newline |
| `receipt.json` | The result of `Ledger.accounting()` for this withdrawal |
| `controls.json` | List of positive checks |
| `attempts.jsonl` | One JSON object per attempt in this scenario, including this run |

In `run.json`, set `schema` to `say-uncheese/run/v1`. Set `run_id` to the folder
name. Give the test a `scenario` name. Record the 40-digit hex Git SHA in `build`.
Use ISO 8601 UTC for `started_at` and `finished_at`. Set `complete` to a boolean.

- `inputs` maps repo paths to hashes of the code that decided the result.
  Include at least `services/renderer_py/render.py`, `services/ledger/ledger.py`
  and `services/guard/guard.py`. A changed or missing input fails as `stale`.
- `files` maps every other file name in the folder to the hash of its exact bytes.
  A changed, missing or unlisted file fails as `hash`. Keep `HEAD` separate
  so the verifier can detect a cut chain.

## Follow the events

Each link has `previous`, `record` and `hash`. The first predecessor is the
UTF-8 text `say-uncheese/evidence/v1`. Later links use the previous digest bytes.
Hash the predecessor and the compact, sorted UTF-8 JSON record in that order.
Prefix each part with its byte length as an unsigned 8-byte big-endian integer.
Store the predecessor and digest in hex.

Keep the records from `collect()` and ledger events in order. Each record has
`layer`, `event`, `source` and `time_ms` (null if unknown). Keep the sandbox
`openshell_policy` event `LOADED`. For layer `ledger`, use the event kind as
`event`. Copy `revision` and the card's `version` where present.

1. Record `queue` for the original card.
2. Record `withdraw` at the committed withdrawal revision.
3. Record `supersede` for the original and `queue` for its replacement at that revision.
4. Record each release as `send` with its version and send revision.
   Include cards sent before withdrawal.

Missing events fail as `missing`. A repeated identity fails as `duplicate`.
Use the layer and event with the version, request ID (`request_id`) or
operation ID (`operation_id`). Each replacement belongs to one original.
Card IDs such as `version` and `ledger_version` outside the receipt fail as
`unexplained`. A policy version is separate.

## Read the receipt

Each entry in `rows` pairs `old_version_id` and `replacement_version_id` at
`withdrawal_revision`. Keep `sent_revision` (null until sent), `release_check`
and `status`. Count `passed` as `K` and `failed` as `F`. The field `failed`
also holds F. Keep `pending` and `unverified` separate.

- `K + F + pending + unverified == N`. N counts all superseded originals.
- `S` counts prior sends. Each entry in `S_rows` has `version_id` and `sent_revision`.
- `D` counts late sends under the old grant. A complete run requires zero
  late sends, pending jobs and unverified results. Bad totals fail as `count`.
- `U_rows` lists cards without dependencies. Keep `version_id`, `snapshot_digest`,
  `current_digest` and `status`. Keep the ledger's unchanged IDs in `U_candidates`
  and totals in `U`, `U_changed` and `U_unknown`.

## Keep controls and attempts

Each control has `name`, `expected`, `observed` and `passed`. A required check
must have `passed: true` and matching values or the run fails as `control`.

- `old-permission` shows the stock gateway grants access again with the guard off.
- `delivery-verifier` shows the verifier flags a planted late release.

Keep each attempt's `run_id`, UTC `started_at` and `outcome` (`pass`, `fail` or
`timeout`). Include timeouts and failed rebuilds. An invalid log or an absent
run ID fails as `attempts`.

CI runs `python3 -I verify_evidence.py --selftest` on temporary examples.
The loop gate has yet to produce run folders, so CI leaves the command without
arguments for later. The older OS04 pairs live outside this format.
