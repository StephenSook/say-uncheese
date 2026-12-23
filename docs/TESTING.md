# Testing

## Run the Python unit tests

Use Python 3.12 with the packages in `requirements-dev.txt`. From the repo root, run

```sh
python -m pytest -q -m "not live"
```

The `live` marker means a test needs a real OpenShell gateway, Docker or the network.
The unit command leaves those tests out. In CI, a selected live test fails at setup
unless the job sets `SAY_UNCHEESE_LIVE=1`.

## What CI runs

These jobs run on pushes to `main` and on pull requests.

- `python (ruff, tests without live)` checks the results of four Python shards.
  One shard also runs Ruff.
- `meta tests (guards prove red, then green)` runs the shell tests in `tests/meta/`.
- `openshell smoke (real gateway, one allow, two denies)` starts a gateway.
  `openshell-egress (real sandbox, every policy change)` checks network access.
  `openshell-live` runs withdrawal tests on local gateways.
- `guard-diff` compares withdrawal decisions. `parity` compares card output across platforms.

CI also checks history, secrets, workflows, public files, Caddy routes, Rust, the web client,
the plugin package and the core scene. `clean-seat` checks a fresh copy.
Only pull requests run `pr-body`.

## Check a saved run

Run this offline from the repo root.

```sh
python3 -I -B eval/core_scene.py --verify evidence/core-scene/20261220T183704.521677Z
```

Each check prints `ok` or `FAIL`. A failure gives the reason and exit code 1.
To check build and age separately, use
`python3 -I -B scripts/check_live_records.py DIR --sha SHA --max-age-hours HOURS`.
It checks the full build SHA and UTC finish time in each `run.json` under `DIR`.
