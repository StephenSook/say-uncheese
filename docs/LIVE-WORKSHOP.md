# Run a live workshop on a Mac

Export the settings before starting Python. The API reads the process environment.
Replace the sample paths and hosts. Keep real secrets in the local keychain or the
host secret store. Give the API a separate session key with at least 32 random
bytes encoded as base64url. Give the picture server a random admin token of at
least 32 characters. The API reads that same secret by variable name.

```dotenv
# Live workshop worker. Export settings before starting Python.
SAY_UNCHEESE_ENVIRONMENT=live
SAY_UNCHEESE_PAGE_ORIGIN=https://page.example.org
SAY_UNCHEESE_SESSION_KEY=replace-me
SAY_UNCHEESE_ORIGIN_ROOT=/path/to/private/origin
SAY_UNCHEESE_EVIDENCE_ROOT=/path/to/private/evidence
SAY_UNCHEESE_PICTURE_HOST=pictures.example.org
SAY_UNCHEESE_PICTURE_ADMIN=http://127.0.0.1:8090
SAY_UNCHEESE_PICTURE_TOKEN_ENV=PICTURE_ADMIN_TOKEN
PICTURE_ADMIN_TOKEN=replace-me
SAY_UNCHEESE_BACKGROUND_HOST=backgrounds.example.org
SAY_UNCHEESE_GATEWAY_CLI=/path/to/openshell/bin/openshell
SAY_UNCHEESE_GATEWAY_ENDPOINT=https://127.0.0.1:17691
SAY_UNCHEESE_INTAKE_BIND=127.0.0.1:8091
SAY_UNCHEESE_SANDBOX_IMAGE=say-uncheese-sandbox:live
SAY_UNCHEESE_MODEL_PROXY_PORT=8093
SAY_UNCHEESE_MODEL_ROUTE=ollama
SAY_UNCHEESE_LOCAL_MODEL=granite4:small-h
OPENCLAW_BIN=/path/to/openclaw/bin/openclaw
SAY_UNCHEESE_OPENCLAW_EXTENSIONS=/path/to/extensions
SAY_UNCHEESE_HELPER_COUNT=3
SAY_UNCHEESE_READY_ROOM=0
SAY_UNCHEESE_READY_ROOM_SECONDS=21600
SAY_UNCHEESE_WORKSHOPS_MAX=1
SAY_UNCHEESE_APPROVAL_TIMEOUT=120
SAY_UNCHEESE_LIVE=0
```

## Keep a room ready

Set `SAY_UNCHEESE_READY_ROOM=1` to start helpers before a visitor arrives.
The deployed worker enables this setting. Warmup uses model calls even if nobody visits.
The worker starts one unused room after recovery or cleanup when the registry is empty.
Only one visitor can take that room. The visitor gets a new session clock.
A visitor who arrives while the room is still starting is asked to check again.
A start that takes longer than 300 seconds is stopped, so it cannot keep the slot.

The worker replaces an unused room after `SAY_UNCHEESE_READY_ROOM_SECONDS`.
Use 600 to 86400 whole seconds. The default is 21600 seconds.
After a failed start or a failed gateway check, the worker waits 60 seconds before
trying again. A visitor who comes during that wait gets a new room of their own.
Each failure doubles the wait up to 1800 seconds. A success resets the delay.

To pause warmup, create `ready-room.off` in `SAY_UNCHEESE_EVIDENCE_ROOT` as the worker user.
The worker cleans up the unused room and leaves a visitor's room alone.
Remove the file to allow warmup again. The core scene script handles this pause itself.

To pause new visits too, create `workshops.off` in the same directory.
Current visitors can finish. New visits get HTTP 503 with `X-Workshop-Reason: paused`
and a retry delay. Remove the file to reopen admission.

## Before the first workshop

1. Start Docker Desktop. For the default local route, start Ollama and load the
   selected model on port 11434. Skip Ollama for the hosted route.
2. Install OpenClaw with the OpenShell plugin under the extensions directory.
   The gateway CLI, gateway server and prover must share the same bin directory.
   If you omit the CLI path, the gateway uses `OPENSHELL_PREFIX` or its local default.
3. Use separate private directories for the pictures and evidence. The API writes
   each upload into the picture server's root. Both processes need the same files.
   An admin connection alone cannot transfer an upload. Neither directory may
   overlap HOME or the repository in either direction. Each worker locks its own
   evidence directory until cleanup ends. Leave `.worker.lock` in place.
4. Route only public picture GET requests under `/p/` to the picture server over
   HTTPS on port 443. Forward the helper ID header. Keep the admin interface private.
   The background host sets the limit for the policy check. Use a separate DNS name.
5. Leave the model proxy port free on `127.0.0.1`. Set `SAY_UNCHEESE_MODEL_PROXY_PORT`
   to change the default port of 8093. Keep it separate from the intake, the gateway and
   the picture and background servers (8090 and 8092).
6. Build the sandbox again whenever the picture host or intake port changes.

```sh
docker build -t "$SAY_UNCHEESE_SANDBOX_IMAGE" \
  --build-arg "PICTURE_HOST=$SAY_UNCHEESE_PICTURE_HOST" \
  --build-arg "INTAKE_BASE=http://host.openshell.internal:${SAY_UNCHEESE_INTAKE_BIND##*:}" sandbox
```

Start the picture server in its own terminal.

```sh
.venv/bin/python -B -m services.picture serve --root "$SAY_UNCHEESE_ORIGIN_ROOT" --host 127.0.0.1 --port 8090
```

## Start the API

Choose one command in a second terminal. The API listens on `127.0.0.1:8080`.
Use the exact page origin without a trailing slash. To serve the same page from two hosts (the site and its mirror), list both, separated by a comma and no space: `https://say-uncheese-web.vercel.app,https://say-uncheese.netlify.app`. The API returns the matching listed origin in its CORS header. It refuses preflight requests from any other origin and leaves CORS headers off their ordinary responses, so a browser on another site cannot read them.

For the default `ollama` route, use the local model.

```sh
.venv/bin/python -B -m services.api
```

For the hosted `requesty` route, store the key in macOS Keychain under
`requesty-api-key`. Keep the picture admin token in a separate variable.
This subshell loads the key for this API run only. It stops if the lookup
fails or returns an empty value.

```sh
(
  set +x
  REQUESTY_API_KEY="$(security find-generic-password -s requesty-api-key -w)" || exit 1
  [ -n "$REQUESTY_API_KEY" ] || exit 1
  export REQUESTY_API_KEY
  export SAY_UNCHEESE_MODEL_ROUTE=requesty
  exec .venv/bin/python -B -m services.api
)
```

The hosted model defaults to `fireworks/nemotron-3-ultra-nvfp4`, NVIDIA
Nemotron 3 Ultra (NVFP4) on Fireworks AI. The defaults live in
[`services/workshop/hosted_models.py`](../services/workshop/hosted_models.py). To change it,
export `SAY_UNCHEESE_HOSTED_MODEL` before running the hosted command. Use the
model ID without a `requesty/` prefix. The workshop adds that prefix when it
builds the OpenClaw profile.

If the hosted model is unavailable, the proxy tries the same model on
`nebius/nvidia/nemotron-3-ultra-550b-a55b`, then
`deepinfra/nvidia/NVIDIA-Nemotron-3-Super-120B-A12B`, then
`fireworks/nemotron-lightning-3.5-30b-a3b`, so the workshop can keep making cards.
All four need a paid Requesty balance.
The proxy moves on when a host refuses the request or sends nothing for 30 seconds.
It then tries that model last, for 120 seconds after a refusal and for 10 minutes
after silence.
Set `SAY_UNCHEESE_HOSTED_FALLBACKS` to a comma-separated list to change the order
or to an empty string to turn off fallbacks.

Every default runs on a host that Requesty's public model list marks as keeping
no data and not training on it. Check any model before you use it:

```bash
python3 -I scripts/check_model_policy.py --model <model-id>
```

With no `--model`, it checks the four defaults, not the worker's overrides. It
fails for NVIDIA's own API (`nvidia/` IDs), whose trial terms forbid production
use, and for any model due to retire before noon US Eastern on Jan 8 2027. The
worker also refuses an `nvidia/` ID in `SAY_UNCHEESE_HOSTED_MODEL` or
`SAY_UNCHEESE_HOSTED_FALLBACKS`. The `model-policy` job in
`.github/workflows/live-probe.yml` runs it on the same schedule as the live probe.

## Check model requests

The workshop starts a loopback proxy before it builds any helper. On both
routes, the proxy checks each request for picture data and known picture digests
before forwarding it. On the hosted route, the proxy replaces the helper's
placeholder with the host's authorization header. OpenClaw never receives the key.

Look in the workshop's private evidence directory for `model-requests.jsonl`.
The workshop record covers every request. Each row contains the verdict and
request metadata without the request body. An attempt file contains only requests
whose `X-Workshop-Helper` tag names that helper while its attempt is open.
Untagged requests stay in the workshop record even when only one attempt is open.
Teardown stops the proxy.

## Limits

The API requires live mode. The live test switch is separate. Set it to 1 only
for an intentional live test. Run one workshop per worker with one to three helpers.
The approval timeout is in seconds. Each workshop starts its own local guarded
gateway and intake. Keep their loopback ports free too.

Leave `SAY_UNCHEESE_WORKER_SOCKET` unset for this local setup. The API runs
the workshop in the same process and needs Docker access.

On the [VM](../deploy/README.md#workshop-on-the-vm), the API calls a separate
worker over a Unix socket. Only the gateway account runs the workshop.
The worker reads its hosted credential from systemd before building helpers.
The API loads its own session credential and listens on loopback.

Stop the API before stopping the picture server. If a previous gateway still
holds the ledger lock after a crash, stop that workshop's gateway and guard
before trying another workshop. Check for leftover sandbox containers.
