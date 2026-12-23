# Say Uncheese

**I said cheese for the Christmas card, then took my photo back, and every card that had not gone out came back without me.**

[Try it](https://say-uncheese-web.vercel.app/) · [Watch the film](https://www.youtube.com/watch?v=x0Yr8jOUaeA) · [See a saved run](https://say-uncheese-web.vercel.app/judge) · [Mirror](https://say-uncheese.netlify.app/) · [Check it yourself](#check-it-yourself) · No account and no key

![Three real screens from the live site: three helpers ask for my picture, I hold one button, and the cards come back rebuilt](docs/images/writeup/moment.png)

_The live site: three helpers ask first, I hold one button, and the cards that had not gone out are rebuilt without me._

Three AI helpers make Christmas cards with your picture. You hold one button to take the picture back. A download that is still running stops. Every card that had not gone out is made again without you, from a blank page.

Built for the [OpenClaw Challenge: Round 2](https://dev.to/challenges/openclaw-2026-12-16) with [OpenClaw](https://github.com/openclaw/openclaw) and [NVIDIA OpenShell](https://github.com/NVIDIA/OpenShell).

## Why I built it

In July 2026, Instagram let anyone make AI images from a public account's photos unless the owner opted out. [WIRED reported](https://www.wired.com/story/meta-now-lets-anyone-use-your-instagram-photos-in-ai-images-unless-you-opt-out/) that opting out stopped new images, but "already existing AI images made with your content will not be deleted". Meta pulled the feature three days later. [European law](https://eur-lex.europa.eu/eli/reg/2016/679/oj/eng) says "It shall be as easy to withdraw as to give consent." I wanted that to work while an AI agent is still using the picture.

## Try it (no login, no key)

- Open [say-uncheese-web.vercel.app](https://say-uncheese-web.vercel.app/). Draw a face, allow the helpers, then press and hold **Hold to take it back**.
- One visit runs at a time. If the page is busy, open [the saved run](https://say-uncheese-web.vercel.app/judge). It shows one real run with its raw files.
- The same page runs at [say-uncheese.netlify.app](https://say-uncheese.netlify.app/).

## How it works

```mermaid
sequenceDiagram
    actor You
    participant Host as Say Uncheese (host)
    participant Helper as OpenClaw helper
    participant Shell as OpenShell sandbox
    You->>Host: add a picture
    Host->>Helper: make two cards
    Helper->>Shell: make-card
    Shell-->>Helper: NO_ACCESS
    Helper->>Shell: openshell-request-access asks for one file
    Shell->>Host: a draft rule
    Host->>You: Allow or Don't allow
    You->>Host: Allow
    Host->>Shell: approve the rule
    Shell->>Shell: card worker downloads the picture
    You->>Host: take my picture back
    Host->>Host: write the withdrawal in the ledger
    Host->>Shell: policy set --wait
    Shell-->>Helper: CUT
    Host->>Host: rebuild from the clean recipe
    Host->>You: receipt
```

1. **You add a picture.** The app starts three OpenClaw helpers and gives each one two cards to make. Each one has its own OpenShell sandbox, and no sandbox can reach your picture until you allow it.
2. **A helper asks.** Its `make-card` skill comes back with `NO_ACCESS`. It runs a second skill that asks OpenShell for one file, on one host, for one program.
3. **You decide.** You see the request and choose Allow or Don't allow. A policy check has to pass before your Allow counts.
4. **You take it back.** The app writes your decision down first. Then it loads a new policy into each sandbox, and OpenShell closes the download that is still open. The sandbox keeps running.
5. **The cards come back without you.** The host draws each unsent card again from a recipe that it saved before any helper had access. It compares the new card with a clean drawing of that recipe pixel by pixel.
6. **You get a receipt.** It says what happened to each card, and which cards had already gone out.

![The loop: a helper asks, I allow, it fetches, I take it back, OpenShell cuts the download, and the cards come back with a receipt](docs/images/writeup/loop.png)

_From one helper's ask to a receipt you can check._

## Where OpenClaw does the work

| What | Where |
| --- | --- |
| Three helpers, each one an OpenClaw agent with its own profile | [`services/broker/helpers.py`](services/broker/helpers.py), [`openclaw/profile`](openclaw/profile) |
| A skill where each helper writes its card's greeting before any picture access, checks it and fixes it. The line stays on the rebuilt card | [`openclaw/skills/write-greeting`](openclaw/skills/write-greeting), [`services/workshop/live.py`](services/workshop/live.py) |
| A skill that makes the card and reports one status word | [`openclaw/skills/make-card`](openclaw/skills/make-card) |
| A skill that asks for access when the sandbox says no | [`openclaw/skills/openshell-request-access`](openclaw/skills/openshell-request-access) |
| OpenShell set as the sandbox backend for the helpers, with web, messaging and memory tools off | [`openclaw/profile/config.json5.tmpl`](openclaw/profile/config.json5.tmpl) |
| A plugin hook, told of each take-back, that blocks helper tool calls naming that picture | [`openclaw/plugin/hooks.js`](openclaw/plugin/hooks.js), [`services/workshop/live.py`](services/workshop/live.py) |
| One helper's own OpenClaw session log from the saved run: `NO_ACCESS`, the ask, `APPROVED_AND_RELOADED`, then `CUT` | [`evidence/openclaw-session`](evidence/openclaw-session/20261220T183704.521677Z) |

The model writes each tool call itself. The job text and [`AGENTS.md`](openclaw/profile/AGENTS.md) name the commands it may run.

## Who does each part

OpenShell enforces. My code decides what to ask it for, and checks what it did.

| What | Who | Where |
| --- | --- | --- |
| A sandbox starts with one rule: the card worker may read its job and hand in a card. Nothing else gets out | OpenShell enforces the policy that my file sets | [`policy/helper.base.yaml`](policy/helper.base.yaml) |
| The helper files one narrow rule through `policy.local` | The helper's skill asks. OpenShell holds it as a draft | [`ask_access.py`](openclaw/skills/openshell-request-access/ask_access.py) |
| `openshell-prover` checks the result against a fixed limit, then a person approves | My broker runs the prover and sends the approval only after Allow. OpenShell applies it | [`services/broker/grants.py`](services/broker/grants.py), [`policy/boundary`](policy/boundary) |
| The take-back loads a new policy into every running sandbox | My broker sends the policy and reads it back. OpenShell loads it and closes the open download | [`services/broker/takeback.py`](services/broker/takeback.py) |
| Later policy writes are checked against the record of withdrawals | My guard decides. The OpenShell gateway calls it, and refuses the write if the guard says no or cannot answer | [`services/guard`](services/guard), [`manifest.toml`](services/guard/manifest.toml) |
| The receipt uses OpenShell's own OCSF event records | OpenShell writes the records. My collector reads them, and also records refusals by my guard and broker | [`services/evidence/collector.py`](services/evidence/collector.py) |

![Two columns: what NVIDIA OpenShell enforces at each step, and what my code asks for and checks](docs/images/writeup/openshell.png)

### Was it really OpenShell that stopped the download?

On the live site, an OpenClaw helper was loading the picture when my recording script sent the take-back, the same request the hold button sends. Then I ran the same download program in a sandbox again, and this time I held the new policy back.

| | New policy loaded | New policy held back |
| --- | --- | --- |
| Started by | an OpenClaw helper | a script |
| Bytes that the picture server sent | 51,213 of 996,302 | 996,302 of 996,302 |
| Bytes that the download program in the sandbox counted | 48,905 | 996,302 |
| Download finished | no | yes |
| Sandbox afterwards | still running | still running |

OpenShell's own log gives the reason for the first one: `L7 tunnel closed before inspection because policy changed`. A harmless download that was open in that sandbox at the same time finished. When my app ran the download program again in the same sandbox, OpenShell denied the request.

Both runs slow the picture down. A sandbox checks for a new policy every 10 seconds, so a fast download could finish first. After a take-back the picture server sends each open download one byte every half second, for up to 15 seconds. If the picture server ended one itself, the receipt would not count it as stopped.

Then my script ran 30 more take-backs on the live server, on build 96487cf. 29 receipts say complete. In the other one, only 2 of 3 sandboxes logged the new policy, so its receipt says incomplete. When all 3 logged it, the last one came a median of 7,703 ms after the take-back, and 11,424 ms at most. The files are in [`evidence/takeback`](evidence/takeback) and [`evidence/e4/timing.json`](evidence/e4/timing.json), and `python3 -I -B eval/run_takeback.py --check` checks them again.

The saved files are in [`evidence/core-scene/20261220T183704.521677Z`](evidence/core-scene/20261220T183704.521677Z), and [the table of every run](evidence/core-scene/README.md) shows the failed ones too. OpenClaw's own session log for one helper in that run, with each tool call the model made, is in [`evidence/openclaw-session`](evidence/openclaw-session/20261220T183704.521677Z/README.md). Two older pairs in [`evidence/os04`](evidence/os04) had the same result before I added the slowdown. [FACTS.md](FACTS.md) lists every number shown here with its source.

![The saved run on the live judge page: the download stopped at 48,905 bytes with the new policy and finished without it, and 6 of 6 cards came back clean](docs/images/writeup/proof.png)

_The saved run, as the live [/judge](https://say-uncheese-web.vercel.app/judge) page shows it._

## Check it yourself

You need Git and Python 3.12. No account and no key.

```sh
git clone https://github.com/StephenSook/say-uncheese
cd say-uncheese
python3.12 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -I scripts/check_claims.py --all-surfaces
.venv/bin/python -B -m pytest -q -m "not live" tests/broker tests/evidence tests/guard
```

To check the saved run above you need Python 3.12 and nothing else:

```sh
python3 -I -B eval/core_scene.py --verify evidence/core-scene/20261220T183704.521677Z
```

It prints one `ok` line for each of its ten checks and exits with 0. If a file it hashes was changed, it prints `FAIL` with the reason and exits with 1. `run.json` holds those hashes and is not hashed itself (see [docs/EVIDENCE.md](docs/EVIDENCE.md)), so an edit to its other fields, such as `finished_at`, does not fail the check.

To see it fail, copy the folder, change one character inside a string in the copy's `receipt.json`, and run the same command on the copy. It prints `FAIL folder hash` and exits with 1. Someone who rewrites the whole folder can also recompute the hashes, so this check shows that the files match their manifest, not who wrote them.

Where this was run: the `clean-seat` job in CI runs both blocks above from a shallow and a full clone on Ubuntu 24.04 with Python 3.12. I ran the saved-run check and the one-character change by hand on macOS 27 with Python 3.12.5 on December 23, 2026.

`check_claims.py` looks for the files and evidence strings listed for WIRED rows in [CLAIMS.md](CLAIMS.md). It checks rows in [FACTS.md](FACTS.md) and compares measured values with the JSON entries they cite. With `--all-surfaces`, it also scans files in [claims/surfaces.txt](claims/surfaces.txt) for listed terms and banned phrases.

### What CI checks on every pull request and every push to main

- **Allowed and denied actions on a real OpenShell.** The `e2e-openshell` workflow installs the pinned OpenShell and checks its SHA-256. `openshell-prover` confirms that each of my policies stays inside the no-photo boundary, and that a control policy that reaches the picture host does not. Then the job boots a real gateway and makes one allowed request and two blocked ones from inside a sandbox. It fails unless OpenShell's own log has the allow line and both deny lines ([scripts/e2e_smoke.sh](scripts/e2e_smoke.sh)).
- **Every policy change.** The `openshell-egress` job in the same workflow runs OpenShell's own lint on the shipped policies, then boots gateways and compares what the same probes reach in a sandbox and in plain Docker ([tests/egress](tests/egress), [tests/live](tests/live)).
- **No secrets in the history or the logs.** The `ci` workflow runs gitleaks over the full history with redacted output, and fails unless it scanned every commit that changes a file ([scripts/scan_secrets.sh](scripts/scan_secrets.sh)). The saved runs and their logs in [evidence/](evidence) are part of that history.

## Run a workshop

A workshop needs Docker, OpenShell, OpenClaw and a model. [versions.lock](versions.lock) pins OpenShell to 0.1.12. [deploy/provision.sh](deploy/provision.sh) sets `OPENCLAW_VERSION` to 2026.12.14.

A local model through Ollama works, so you do not need a paid key. Follow [docs/LIVE-WORKSHOP.md](docs/LIVE-WORKSHOP.md). For a server, see [deploy/README.md](deploy/README.md).

## Limits

- A card that has already gone out stays out. The receipt counts it.
- If a download finished before you took the picture back, those bytes did reach that sandbox. The card made from them is held and replaced.
- A helper may still be working after its download is closed. The helpers share 45 seconds to finish, and then the host ends the turns that are left so that the receipt can finish. The sandboxes keep running.
- If the app cannot prove a step, the receipt says `incomplete`. The server keeps a workshop's records after it closes only when the take-back completed.
- The guard is tested on the paths listed in the tests. I do not claim more than those.

## Find your way around

| Folder | What is in it |
| --- | --- |
| [`web`](web) | The page. TypeScript, no framework |
| [`services/api`](services/api) | Sessions, uploads and events |
| [`services/workshop`](services/workshop), [`services/worker`](services/worker) | One visit from start to finish |
| [`services/broker`](services/broker) | Helpers, approvals, take-back, rebuild |
| [`services/ledger`](services/ledger) | The record of consent. SQLite |
| [`services/guard`](services/guard) | The gateway interceptor |
| [`services/evidence`](services/evidence) | Log reading and receipts |
| [`sandbox/card-worker`](sandbox/card-worker) | The Rust worker downloads the picture and posts it to the host. |
| [`services/card_intake`](services/card_intake) | The host checks the picture and draws the card. |
| [`eval`](eval), [`evidence`](evidence) | Experiments and their raw results |
| [`docs`](docs) | API, settings, evidence format, deployment |

## Disclosures

- **Models.** The hosted site uses NVIDIA Nemotron 3 models through Requesty, a paid service. Requesty's public model list marks all four default models as running on hosts that keep no data and do not train on it. [`scripts/check_model_policy.py`](scripts/check_model_policy.py) checks those published fields on a schedule, and the worker refuses NVIDIA's own trial API. The model names are in [`services/workshop/hosted_models.py`](services/workshop/hosted_models.py). A local run can use Ollama.
- **Other people's work.** Vercel hosts the main site. Netlify hosts the mirror. [THIRD-PARTY.md](THIRD-PARTY.md) lists package licences and service credits.
- **Pictures.** The test picture in this repo is a drawing. Card recipients are made up.
- **AI tools.** Claude Code and Codex helped to write this code.
- **Earlier work.** None. This project started after the challenge opened on 2026-12-16. The first commit is from 2026-12-18.

## License

Apache-2.0. See [LICENSE](LICENSE).
