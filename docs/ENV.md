# Environment variables

Use `scripts/env.example.sh` as a reference. Run scripts from the repo root.
An empty entry has no fixed default. Supply required values before starting the service.
Keep local secrets in the OS keychain and server secrets in the host's secret store.
The proxy URLs can carry credentials. The lowercase versions must match the uppercase versions.
The login shell supplies HOME and PATH. The example keeps both values.
The gateway also checks the versioned OpenShell directory when the default is missing.
The deployment scripts set their own installation prefix.

| Name | Set by | Secret | Default |
| --- | --- | --- | --- |
| `BACKGROUND_ADMIN_TOKEN` | Origin operator | yes | empty |
| `BACKGROUND_CHUNK_SIZE` | Origin unit (bytes) | no | 2048 |
| `BACKGROUND_DELAY` | Origin unit (seconds) | no | 0.5 |
| `BACKGROUND_MAX_TRANSFER_SECONDS` | Origin unit (seconds) | no | 20 |
| `BASE_REF` | Core gate job (pull request base branch) | no | empty |
| `BEFORE` | Core gate job (the tip before a push; checks the whole pushed range) | no | empty |
| `BODY` | Pull request job | no | empty |
| `CARD_PARITY_RESULTS` | Actions parity job (target results and vector lists) | no | empty |
| `CARGO_HOME` | Developer | no | $HOME/.cargo |
| `CI` | Actions runner (true on CI) | no | empty |
| `CI_VERDICT_FIXTURE` | Verdict tests | no | empty |
| `CONTENDER` | Deployment tests | no | empty |
| `CORRUPT` | Deployment tests | no | empty |
| `CREDENTIALS_DIRECTORY` | systemd (private credential directory) | no | empty |
| `E2_PATH` | E2 workflow matrix (one path name per job) | no | empty |
| `EVENT` | Core gate job (event name; empty runs locally against origin/main) | no | empty |
| `FAIL_TRANSFER` | Deployment tests | no | empty |
| `FAKE_VM` | Deployment tests | no | empty |
| `GH_TOKEN` | Live-probe visit-due job (the run's own read-only `github.token`) | yes | empty |
| `GITHUB_OUTPUT` | Actions runner | no | empty |
| `GITHUB_PATH` | Actions runner | no | empty |
| `GITHUB_REPOSITORY` | Actions runner | no | StephenSook/say-uncheese |
| `GITHUB_RUN_ATTEMPT` | Actions runner | no | 1 |
| `GITHUB_RUN_ID` | Actions runner | no | random UUID locally |
| `GITHUB_WORKSPACE` | Actions runner | no | empty |
| `GITLEAKS` | Secrets scan (path of the gitleaks binary) | no | gitleaks |
| `GUARD_ORACLE_BIN` | Guard tests (path to a prebuilt oracle) | no | empty |
| `HOME` | Login shell | no | $HOME |
| `HTTPS_PROXY` | Sandbox proxy | yes | empty |
| `HTTP_PROXY` | Sandbox proxy | yes | empty |
| `INSTANCE` | Deployment operator | no | su-worker |
| `NO_PROXY` | Sandbox operator | no | empty |
| `OFFLIMITS` | Developer (path outside the repo, one hex colour per line) | no | empty |
| `OPENCLAW_BIN` | Helper operator | no | $HOME/.local/opt/openclaw/bin/openclaw |
| `OPENCLAW_OVERRIDE` | Manual openshell-live run (an OpenClaw version to try instead of the pin) | no | empty |
| `OPENSHELL_LOCAL_TLS_DIR` | Smoke script in its temporary home | no | $HOME/.local/state/openshell/tls |
| `OPENSHELL_PREFIX` | Gateway operator | no | $HOME/.local/opt/openshell |
| `PATH` | Login shell | no | $PATH |
| `PER_ARM` | E2 workflow dispatch input (attempts per arm, 1 to 999) | no | 30 |
| `PICTURE_ADMIN_TOKEN` | Origin operator | yes | empty |
| `PICTURE_CHUNK_SIZE` | Origin unit (bytes) | no | 2048 |
| `PICTURE_DELAY` | Origin unit (seconds) | no | 0.5 |
| `PICTURE_HOLD_SECONDS` | Origin unit (seconds) | no | 15 |
| `PICTURE_MAX_TRANSFER_SECONDS` | Origin unit (seconds) | no | 20 |
| `PICTURE_READ_KEY` | OpenShell live fixture (generated for each test, placeholder inside the sandbox) | yes | empty |
| `PREFIX` | OpenShell installer | no | $HOME/.local/opt/openshell |
| `PROJECT` | Deployment operator | no | say-uncheese-2026 |
| `PYTHON` | Policy lint caller (falls back to python3) | no | .venv/bin/python |
| `REQUESTY_API_KEY` | Workshop operator (required for the hosted route) | yes | empty |
| `RUNNER_ENVIRONMENT` | Actions runner (github-hosted on hosted runners) | no | empty |
| `RUNNER_TEMP` | Actions runner | no | empty |
| `SAY_UNCHEESE_API_UID` | Provisioner (numeric API user ID) | no | empty |
| `SAY_UNCHEESE_APPROVAL_TIMEOUT` | Workshop operator (seconds) | no | 120.0 |
| `SAY_UNCHEESE_BACKGROUND_ADMIN` | Origin operator or live tester | no | empty |
| `SAY_UNCHEESE_BACKGROUND_ASSET` | Origin operator or live tester | no | empty |
| `SAY_UNCHEESE_BACKGROUND_FILE` | Origin operator or live tester | no | empty |
| `SAY_UNCHEESE_BACKGROUND_HOST` | Origin operator or live tester | no | empty |
| `SAY_UNCHEESE_BUILD_SHA` | Web build | no | git rev-parse HEAD |
| `SAY_UNCHEESE_DENY` | Developer | no | $HOME/.config/say-uncheese/deny-strings.txt |
| `SAY_UNCHEESE_ENVIRONMENT` | Service operator (the API starts only when this is live) | no | empty |
| `SAY_UNCHEESE_EVIDENCE_ROOT` | Workshop operator | no | empty |
| `SAY_UNCHEESE_GATEWAY_CLI` | Workshop operator (absolute path to the openshell CLI) | no | $OPENSHELL_PREFIX/bin/openshell |
| `SAY_UNCHEESE_GATEWAY_ENDPOINT` | Workshop operator (loopback gateway URL) | no | https://127.0.0.1:17691 |
| `SAY_UNCHEESE_HELPER_COUNT` | Workshop operator (1, 2 or 3) | no | 3 |
| `SAY_UNCHEESE_HOSTED_FALLBACKS` | Workshop operator (hosted route only, up to 5 comma-separated IDs, 1 to 200 printable characters each without spaces, empty disables fallback) | no | nebius/nvidia/nemotron-3-ultra-550b-a55b,deepinfra/nvidia/NVIDIA-Nemotron-3-Super-120B-A12B,fireworks/nemotron-lightning-3.5-30b-a3b |
| `SAY_UNCHEESE_HOSTED_MODEL` | Workshop operator (empty uses the default) | no | fireworks/nemotron-3-ultra-nvfp4 |
| `SAY_UNCHEESE_IDLE_SECONDS` | Workshop operator (whole seconds from 60 to 1800, longer than the page's 45 second check-in. A workshop with no request for this long gives up its slot when another visitor asks for one) | no | 120 |
| `SAY_UNCHEESE_INTAKE_BIND` | Workshop operator (loopback intake address) | no | 127.0.0.1:8091 |
| `SAY_UNCHEESE_LIVE` | Live test job | no | empty |
| `SAY_UNCHEESE_LIVE_DIAG` | Live tester (folder that receives the evidence of a failed live take-back) | no | empty |
| `SAY_UNCHEESE_LOCAL_MODEL` | Live tester | no | granite4:small-h |
| `SAY_UNCHEESE_MODEL_PROXY_PORT` | Workshop operator (loopback model proxy) | no | 8093 |
| `SAY_UNCHEESE_MODEL_ROUTE` | Workshop operator (`ollama` or `requesty`) | no | ollama |
| `SAY_UNCHEESE_OPENCLAW_EXTENSIONS` | Helper operator | no | $HOME/.openclaw-r2/extensions |
| `SAY_UNCHEESE_ORIGIN_ROOT` | Workshop operator | no | empty |
| `SAY_UNCHEESE_OWNER_DELIVERY` | Manual server tester (1 enables the real Telegram test in pytest) | no | empty |
| `SAY_UNCHEESE_OWNER_ROUTES` | Workshop operator (comma-separated provider IDs, empty allows none) | no | ollama |
| `SAY_UNCHEESE_OWNER_TOKEN_FILE` | API operator (path to the SHA-256 digest file, empty disables owner mode) | no | empty |
| `SAY_UNCHEESE_PAGE_ORIGIN` | Service operator (exact page origins, comma-separated, no spaces, no trailing slash) | no | empty |
| `SAY_UNCHEESE_PICTURE_ADMIN` | Origin operator or live tester | no | empty |
| `SAY_UNCHEESE_PICTURE_ASSET` | Origin operator or live tester | no | empty |
| `SAY_UNCHEESE_PICTURE_ASSET_WITHHOLD` | Live tester | no | empty |
| `SAY_UNCHEESE_PICTURE_FILE` | Origin operator or live tester | no | empty |
| `SAY_UNCHEESE_PICTURE_HOST` | Origin operator or live tester | no | empty |
| `SAY_UNCHEESE_PICTURE_TOKEN_ENV` | Workshop operator (name of the variable that holds the picture admin token) | no | PICTURE_ADMIN_TOKEN |
| `SAY_UNCHEESE_READY_ROOM` | Workshop operator (0 disables warmup, 1 keeps one unused room ready) | no | 0 |
| `SAY_UNCHEESE_READY_ROOM_SECONDS` | Workshop operator (maximum age of an unused room, 600 to 86400 whole seconds) | no | 21600 |
| `SAY_UNCHEESE_REPO` | Release checker (owner/repo of the GitHub release to check) | no | StephenSook/say-uncheese |
| `SAY_UNCHEESE_REQUIRE_CADDY` | Caddy job | no | empty |
| `SAY_UNCHEESE_SANDBOX_IMAGE` | Workshop operator (helper sandbox image tag) | no | say-uncheese-sandbox:live |
| `SAY_UNCHEESE_SESSION_KEY` | Service operator | yes | empty |
| `SAY_UNCHEESE_TELEGRAM_OWNER_FILE` | Worker operator (owner ID path) | no | /etc/say-uncheese/telegram/telegram-owner-id |
| `SAY_UNCHEESE_TELEGRAM_TOKEN_FILE` | Worker operator (bot token path) | no | /etc/say-uncheese/telegram/telegram-bot-token |
| `SAY_UNCHEESE_TEST_SHARD` | Python CI tests (one-based i/N, for example 2/4) | no | unset runs all selected tests |
| `SAY_UNCHEESE_WORKER_SOCKET` | VM units (Unix socket path) | no | empty |
| `SAY_UNCHEESE_WORKSHOPS_MAX` | Workshop operator | no | 1 |
| `SKILLSPECTOR_PYTHON` | Plugin package check caller (Python that installs SkillSpector) | no | python3 |
| `SMOKE_OUT` | Smoke test caller | no | .run/smoke |
| `SMOKE_PORT` | Smoke test caller | no | 17690 |
| `STILLS_ORIGIN` | Stills script (page origin) | no | empty |
| `STILLS_OUT` | Stills script (capture directory) | no | empty |
| `STILLS_VISIT` | Stills script (1 starts a visit) | no | 0 |
| `SUDO_USER` | sudo (the operator who ran the core scene wrapper; owns the copied evidence) | no | empty |
| `SU_RELEASE_DIR` | Deployment script | no | empty |
| `TEST_MODEL_AUTH` | Unit tests | yes | empty |
| `TEST_SESSION_KEY` | Unit tests | yes | empty |
| `TMPDIR` | Web release lock and private build directory | no | /tmp |
| `UNCHEESE_SNAPSHOT_DIR` | Mobile snapshot tests (folder outside the repo for screen captures; unset writes none) | no | empty |
| `VITE_SAY_UNCHEESE_API_ORIGIN` | Web build | no | page origin when unset |
| `VITE_SAY_UNCHEESE_APPROVAL_TIMEOUT` | Web build (seconds the approval card stays open; match the workshop's approval timeout) | no | 120 |
| `VM_HOST` | Deployment operator | no | empty |
| `WITHDRAWAL_GUARD_TOKEN` | Service operator | yes | empty |
| `WRONG_URL` | Live probe job (an https URL that is not ours, to prove the probe fails) | no | empty |
| `ZONE` | Deployment operator | no | us-east1-b |
| `http_proxy` | Sandbox proxy | yes | empty |
| `https_proxy` | Sandbox proxy | yes | empty |
| `no_proxy` | Sandbox operator | no | empty |
