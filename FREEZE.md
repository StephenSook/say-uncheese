# Freeze

The product is frozen so the measured runs and the submission describe one build.

freeze: 2026-12-22T20:10Z
build: 96487cfea9a76dbba182dbbf9378caed8e6bd3f6

After the freeze, only four kinds of change land: claim-correcting, guard-adding, test-adding
and documentation changes. No deploy follows until the measured runs end. Late wishes are
written down and triaged, not built.

The local hook `scripts/hooks/pre-commit.d/10-freeze.sh` stops a commit that touches a frozen
path. A claim-correcting change may pass with `SAY_UNCHEESE_FREEZE_REASON` set to the claim it
corrects; the hook prints the reason. `tests/meta/test_freeze_hook.sh` proves the hook refuses.

## Frozen paths

Everything that ships to the server, the page or the phones:

- `services/`
- `sandbox/`
- `crates/`
- `openclaw/`
- `policy/`
- `deploy/`
- `schema/`
- `web/` except `web/tests/`
- `ios/`
- `android/`
- `netlify.toml`
- `vercel.json`
- `versions.lock`
- `requirements-worker.in`
- `requirements-worker.txt`
- `scripts/gen_front_config.py`
- `scripts/check_front.py`
- `scripts/deploy_front.sh`
