# Claims

A **WIRED** row lists files, evidence strings and a test or command to run.
A **PLANNED** row records work we do not yet claim.

`scripts/check_claims.py` checks that the files and evidence strings in each
WIRED row exist. It requires a proof entry but does not run the proof.
It checks tags and sources in [FACTS.md](FACTS.md) and compares measured
values with the JSON entries they cite. It also scans deployment settings
for switches that enable test substitutes.

With `--all-surfaces`, the script scans the files that match
[claims/surfaces.txt](claims/surfaces.txt). It flags terms below that lack
a WIRED row and phrases that match the "Never claimed" patterns.

A proof under `tests/live/` needs a running OpenShell gateway, so the
`not live` CI job skips it. Some run in `e2e-openshell.yml`,
`openshell-live.yml` or `live-takeback.yml`. The proofs for C01, C06, C07
and C15 run in no workflow: run them by hand with `SAY_UNCHEESE_LIVE=1` on a
gateway host. Each of those rows also cites a saved run under `evidence/`.

## Claims

| id | status | claim | files | evidence | proof |
|---|---|---|---|---|---|
| C01 | WIRED | OpenClaw runs the helpers and the card job | `openclaw/skills/make-card/SKILL.md`, `services/broker/helpers.py`, `evidence/core-scene/20261220T183704.521677Z/records.json` | `services/broker/helpers.py::class HelperRunner`; `evidence/core-scene/20261220T183704.521677Z/records.json::cd skills/make-card && python3 make_card.py --job card-1` | `tests/live/test_one_card.py` |
| C02 | WIRED | NVIDIA OpenShell is OpenClaw's sandbox backend, one sandbox per helper | `openclaw/profile/config.json5.tmpl` | `openclaw/profile/config.json5.tmpl::"backend": "openshell"` | `tests/broker/test_openclaw_profile.py` |
| C03 | WIRED | Deny by default, with one L7 REST rule in enforce mode | `policy/helper.base.yaml`, `services/broker/grants.py` | `policy/helper.base.yaml::enforcement: enforce` | `tests/broker/test_grants.py` |
| C04 | WIRED | The helper asks OpenShell for one narrow rule itself | `openclaw/skills/openshell-request-access/SKILL.md`, `openclaw/skills/openshell-request-access/ask_access.py` | `openclaw/skills/openshell-request-access/ask_access.py::v1/proposals` | `tests/skills/test_ask_access.py` |
| C05 | WIRED | A person approves each rule, and a prover check of the effective policy gates it | `services/broker/grants.py` | `services/broker/grants.py::class Approver` | `tests/broker/test_grants.py` |
| C06 | WIRED | OpenShell closed the open download when the rule was removed, while the sandbox kept running | `services/broker/takeback.py`, `eval/run_cut_pair.py`, `evidence/os04/20261218T195350Z/pair.json` | `eval/run_cut_pair.py::withhold`; `evidence/os04/20261218T195350Z/pair.json::"status": "cut"` | `tests/live/test_inflight_cut.py` |
| C07 | WIRED | With the policy push withheld, the same download finished | `eval/run_cut_pair.py`, `evidence/os04/20261218T195350Z/pair.json` | `evidence/os04/20261218T195350Z/pair.json::"status": "not_cut"` | `tests/live/test_inflight_cut.py` |
| C08 | WIRED | Each refusal by OpenShell is read from OpenShell's own OCSF log line. A refusal by my guard or broker is labelled as theirs | `services/evidence/collector.py` | `services/evidence/collector.py::gateway-ocsf`; `services/evidence/collector.py::row["refused_by"] = "guard"` | `tests/evidence/test_collector.py` |
| C09 | WIRED | Unsent cards are rebuilt from a blank canvas and checked pixel by pixel | `services/broker/rebuild.py` | `services/broker/rebuild.py::def verified_replacement` | `tests/broker/test_rebuild.py` |
| C10 | WIRED | The card worker inside each sandbox is a small static Rust binary | `sandbox/card-worker/Cargo.toml`, `sandbox/Dockerfile` | `sandbox/Dockerfile::COPY card-worker/src ./src` | `cargo test --manifest-path sandbox/card-worker/Cargo.toml` |
| C11 | WIRED | After the take-back, a new request for the picture from the same sandbox was denied by OpenShell. The app makes this request, not the helper | `services/workshop/live_facts.py`, `eval/core_scene.py`, `evidence/core-scene/20261220T183704.521677Z/records.json` | `evidence/core-scene/20261220T183704.521677Z/records.json::Transparent TCP denied before relay` | `python3 -I -B eval/core_scene.py --verify evidence/core-scene/20261220T183704.521677Z` |
| C12 | WIRED | The guard refused every re-grant path we tested live | `services/guard/guard.py`, `services/guard/matching.py`, `tests/live/test_guard_matrix.py` | `services/guard/guard.py::decision = "deny" if reason else "allow"` | `tests/live/test_guard_matrix.py` |
| C13 | WIRED | If the guard cannot answer, the OpenShell gateway refuses the write (`fail_closed`) | `services/guard/manifest.toml`, `services/broker/gateway.py`, `tests/live/test_guard_supervision.py` | `services/guard/manifest.toml::failure_policy = "fail_closed"`; `services/broker/gateway.py::manifest.failure_policy == "fail_closed"` | `tests/live/test_guard_supervision.py` |
| C14 | WIRED | My script ran 30 take-backs on the live server on build 96487cf. 29 receipts say complete. In the other, one of 3 sandboxes never logged the new policy, so its receipt says incomplete. The totals N, K, F, U and D are in the summary | `eval/run_takeback.py`, `eval/timing.py`, `evidence/takeback/summary.json`, `evidence/e4/timing.json` | `evidence/takeback/summary.json::"attempts": 30`; `evidence/takeback/summary.json::"passed": 29`; `evidence/takeback/20261223T001719.730754Z/receipt.json::"takeback": "incomplete"` | `tests/eval/test_run_takeback.py` |
| C15 | WIRED | Before forwarding a model request, the proxy checks its body for image fields, known picture hashes and long encoded byte sequences. It can miss other encodings or data split across requests. | `services/model_proxy/proxy.py`, `tests/live/test_model_payload.py` | `services/model_proxy/proxy.py::rule = _inspect(body, digests)`; `evidence/model-payload/20261222T091937.963713Z/payload.json::"verdict": "picture_digest"` | `bash deploy/run_model_payload.sh su-worker` |
| C16 | WIRED | A visit's token opens only its own workshop. The session store can close one workshop and leave every other one open. The running service does not call that yet, so a token ends at its expiry | `services/api/session.py` | `services/api/session.py::hmac.compare_digest(tag, self._tag(fields))`; `services/api/session.py::def close(self, workshop_id: str) -> None:` | `tests/api/test_ownership.py` |
| C17 | WIRED | The live link needs no login: one request opens a workshop with its own visit token. The workshop is ready only after each helper's OpenClaw agent finishes one turn through the hosted model route. The saved run keeps helper-1's OpenClaw session, with every tool call the model made | `web/src/api/client.ts`, `services/api/routes.py`, `services/workshop/live.py`, `services/workshop/service.py`, `evidence/openclaw-session/20261220T183704.521677Z/helper-1.transcript.jsonl` | `web/src/api/client.ts::this.client.POST("/v1/workshops", {`; `services/api/routes.py::Route("POST", "/v1/workshops", "_create")`; `services/workshop/live.py::route_key(self.settings.model_route)`; `services/workshop/live.py::warm = runner.warm(session, attempt)`; `services/workshop/service.py::self.log.append("workshop.ready", {"helpers": self.helpers})`; `evidence/openclaw-session/20261220T183704.521677Z/helper-1.transcript.jsonl::"modelId": "nvidia/nemotron-3-ultra-550b-a55b"` | `python3 -I -B -m pytest tests/evidence/test_openclaw_session.py tests/api/test_app.py tests/workshop/test_live_environment.py` |
| C18 | WIRED | Requesty routes the hosted model requests, and the model names are in the code | `services/broker/openclaw_profile.py`, `services/workshop/hosted_models.py` | `services/broker/openclaw_profile.py::router.requesty.ai`; `services/workshop/hosted_models.py::nebius/nvidia/nemotron-3-ultra-550b-a55b` | `tests/broker/test_requesty.py` |
| C19 | WIRED | Third-party code and services are credited | `THIRD-PARTY.md`, `scripts/check_third_party.py` | `THIRD-PARTY.md::How we credit it` | `tests/meta/test_third_party.py` |
| C20 | WIRED | Tool versions are pinned | `versions.lock`, `scripts/preflight.sh` | `versions.lock::openshell=0.1.12` | `tests/meta/test_ci_mirror.py` |
| C21 | WIRED | Landlock blocks the helper's writes outside `/sandbox` and `/tmp`, checked beside a plain container run as the same user | `policy/helper.base.yaml`, `tests/live/test_landlock_control.py`, `tests/live/probes/landlock.py` | `policy/helper.base.yaml::compatibility: hard_requirement`; `tests/live/test_landlock_control.py::no write refused only by Landlock` | `tests/live/test_landlock_control.py` |
| C22 | WIRED | A `/takeback` command registered in OpenClaw asks the open workshop to take the picture back | `openclaw/plugin/command.js`, `services/broker/openclaw_profile.py`, `services/workshop/live.py` | `openclaw/plugin/command.js::name: "takeback"`; `services/workshop/live.py::write_session(profile.directory(home), self.workshop_id, token)` | `openclaw/plugin/test/command.test.js` |
| C23 | WIRED | The iPhone app from TestFlight (build 2) ran one whole visit against the live server on a physical iPhone 17 Pro, and its receipt says complete. A UI script tapped Allow and held the take-back button | `ios/`, `evidence/device/ios.json`, `scripts/check_device_run.py` | `evidence/device/ios.json::"distribution": "TestFlight"`; `evidence/device/ios.json::"build": "2"`; `evidence/device/ios.json::"physical": true`; `evidence/device/ios.json::"status": "complete"` | `python3 -I -B scripts/check_device_run.py evidence/device/ios.json` |
| C24 | WIRED | The Android app from the GitHub release ran one whole visit against the live server on a physical Pixel 10, and its receipt says complete. A UI script tapped Allow and held the take-back button | `android/`, `evidence/device/android.json`, `evidence/release/android.json`, `scripts/check_device_run.py` | `evidence/device/android.json::"distribution": "GitHub Release android-v0.1.0"`; `evidence/device/android.json::"physical": true`; `evidence/device/android.json::"status": "complete"`; `evidence/release/android.json::"tag": "android-v0.1.0"` | `python3 -I -B scripts/check_device_run.py evidence/device/android.json` |
| C25 | WIRED | The OpenClaw plugin is published on ClawHub, built from this repo | `openclaw/plugin/package.json`, `evidence/clawhub/say-uncheese-0.1.1.json` | `evidence/clawhub/say-uncheese-0.1.1.json::"publication_state": "published"` | `tests/meta/test_clawhub_record.py` |
| C26 | WIRED | "Check this card" redraws a rebuilt card in the browser and passes only the exact clean file | `crates/card-core/src/browser.rs`, `web/src/check/wasm.ts` | `crates/card-core/src/browser.rs::i32::from(png == delivered)` | `tests/renderer/test_card_file.py` |
| C27 | WIRED | The owner can use a photo after the workshop checks its model call, route and request record | `services/api/images.py`, `services/workshop/live.py`, `services/workshop/service.py`, `services/worker/server.py` | `services/workshop/service.py::room.env.owner_model_check()`; `services/workshop/service.py::room.env.owner_ready()`; `services/worker/server.py::op == "put_photo"` | `tests/api/test_owner.py` |
| C28 | WIRED | The iOS client sends approval and take-back requests to the current workshop | `ios/SayUncheese/API/APIClient.swift` | `ios/SayUncheese/API/APIClient.swift::post(request("approve", workshop), body)`; `ios/SayUncheese/API/APIClient.swift::post(request("takeback", workshop))` | `ios/SayUncheeseTests/APIClientTests.swift` |
| C29 | WIRED | The Android client sends approval and take-back requests to the current workshop | `android/app/src/main/java/app/sayuncheese/android/api/ApiClient.kt` | `android/app/src/main/java/app/sayuncheese/android/api/ApiClient.kt::privateRoute(w, "approve").postJson`; `android/app/src/main/java/app/sayuncheese/android/api/ApiClient.kt::privateRoute(w, "takeback").postJson()` | `android/app/src/test/java/app/sayuncheese/android/ApiClientTest.kt` |

## Terms

A public file that names a term must have at least one WIRED claim behind it.

| term | claims |
|---|---|
| OpenClaw | C01, C02 |
| OpenShell | C02, C03, C06 |
| NVIDIA | C02 |
| OCSF | C08 |
| Rust | C10 |
| Requesty | C18 |
| Landlock | C21 |
| iOS | C23 |
| iPhone | C23 |
| TestFlight | C23 |
| Android | C24 |
| APK | C24 |
| ClawHub | C25 |

## Never claimed

Patterns are case-insensitive regular expressions.

| pattern | why |
|---|---|
| `can(?:not\|'t) come back` | the guard refused the paths we tested; we do not claim every path |
| `\bdelivered\b` | we know a card was released by our app, not that a person received it |
| `\bfirst (?:ever\|to)\b\|\bworld'?s first\b` | we cannot check every other project |
| `\bthe only (?:tool\|project\|entry\|agent\|app)\b` | we cannot check every other project |
| `\bevery tool call\b` | only the calls we record are covered |
| `after I clicked` | timings come from logs, not from a click |
| `supervisor middleware` | not used as a control |
| `\brecall(?:ed\|s\|ing)?\b` | cards that already went out are counted, never recalled |
