SHELL := /bin/bash
export PATH := $(CURDIR)/.venv/bin:$(PATH)
export GITHUB_WORKSPACE := $(CURDIR)
.PHONY: preflight ci-local guard-tests

# Tool versions match versions.lock.
preflight:
	bash scripts/preflight.sh

# Every CI command in the order CI runs it (scripts/check_ci_mirror.py proves this).
ci-local:
	@changes="$$(git status --porcelain --untracked-files=all)" || exit 1; \
	if [[ -n "$$changes" ]]; then \
		echo "ci-local: clean-seat tests HEAD only. Commit or set aside uncommitted changes first." >&2; exit 1; \
	fi
	bash scripts/scan_secrets.sh
	bash scripts/check_trailers.sh HEAD
	bash scripts/check_forbidden_files.sh
	python3 -I scripts/check_api_version.py
	python3 -I scripts/check_claims.py --all-surfaces
	python3 -I scripts/facts.py --check
	zizmor --min-severity medium .github/workflows/
	python -B -I scripts/public_checklist.py --selftest
	python -B -I scripts/public_checklist.py
	python -B -I scripts/art_manifest.py --check
	python -B -m pytest -q tests/meta/test_actions_pinned.py
	bash scripts/check_env.sh
	python -B scripts/check_ci_mirror.py
	python -B -I scripts/gen_front_config.py --check
	python -B -I scripts/gen_front_config.py --selftest
	python -B -I scripts/check_front.py --selftest
	python -B -m pytest -q deploy/tests/test_netlify_deploy_budget.py
	bash scripts/run_meta_tests.sh
	ruff check .
	ruff format --check .
	python -m pytest -q -m "not live"
	python -B -I scripts/check_third_party.py --check
	python -I scripts/check_live.py --selftest
	python3 -I verify_evidence.py --selftest
	SAY_UNCHEESE_REQUIRE_CADDY=1 python -m pytest -q deploy/tests/test_caddyfile.py
	cd sandbox/card-worker && rustc --version
	cd sandbox/card-worker && cargo fmt --check
	cd sandbox/card-worker && cargo clippy --locked --all-targets --all-features -- -D warnings
	cd sandbox/card-worker && cargo test --locked --all-features
	cd sandbox/card-worker && cargo test --locked
	cd web && npm run check:api
	cd web && npm run typecheck
	cd web && npm run test
	cd web && npm exec -- vitest run --root ../openclaw/plugin --globals --no-cache --pool=threads
	cd web && npm run build
	cd web && python3 -I ../scripts/bundle_budget.py --dist dist --check
	cd web && npm run e2e
	bash scripts/plugin_package_check.sh
	bash scripts/core_gate.sh
	bash scripts/clean_seat.sh "$$(git rev-parse HEAD)" .
	# Live Linux runners provide OpenShell, Docker and a local DNS entry for other.test.
	@if [[ "$$SAY_UNCHEESE_LIVE" == 1 ]]; then \
		SAY_UNCHEESE_LIVE=1 .venv/bin/python -B -m pytest -m live -q tests/egress tests/live/test_landlock_control.py tests/live/test_deny_rule.py tests/live/test_placeholder.py; \
	fi

guard-tests:
	python -B -m pytest -q -p no:cacheprovider -m "not live" tests/guard
