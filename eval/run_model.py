"""MD02 smoke settings: one fresh Requesty helper, one globe card, the snowman
drawing and an eval approval. Keep the worker's timeouts. Run five times by
default. Wall time includes setup, warm-up, verification and teardown.

"model" is the model the helper asked for. "answered" counts the replies from each
model, because the proxy moves to a backup when a host fails.

Only the two reports leave the worker. Attempt paths start at its private
evidence root. Check mode uses only the standard library and verify_evidence.
"""

import argparse
import json
import os
import re
import secrets
import subprocess
import sys
from collections import Counter
from contextlib import ExitStack, closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from verify_evidence import loads, require, utc  # noqa: E402

ROOT = Path("evidence/md02")
# The product's own defaults, in order. A test keeps them equal to the worker's.
MODELS = (
    "nebius/nvidia/nemotron-3-ultra-550b-a55b",
    "fireworks/nemotron-3-ultra-nvfp4",
    "deepinfra/nvidia/NVIDIA-Nemotron-3-Super-120B-A12B",
    "fireworks/nemotron-lightning-3.5-30b-a3b",
)
ACTOR = "test-fixture:md02"
HELPER = "helper-1"
TEMPLATE = "globe-v1"
STAMP = "%Y%m%dT%H%M%S.%fZ"
STAGES = ("setup", "boot", "card", "verify", "release", "teardown", "records")
ERRORS = ("timeout", "failed", "unverified")
COUNT = (
    "Count POST /chat/completions with pass or upstream_error in each warm and card "
    "attempt's model-requests.jsonl. Exclude local refusals and the workshop copy."
)


def percentile(values, percent):
    """Nearest rank, including failed attempts."""
    return sorted(values)[(len(values) * percent - 1) // 100]


def answers(requests):
    """Count successful replies by the model that gave each one, not the one asked."""
    last = [request["tries"][-1] for request in requests if request["tries"]]
    return dict(Counter(t["model"] for t in last if t["status"] and 200 <= t["status"] < 300))


def summary(rows):
    times = [row["wall_ms"] for row in rows]
    require(len({row["model"] for row in rows}) == 1)
    return dict(
        smoke=True,
        fixture="snowman",
        template=TEMPLATE,
        helpers=1,
        route="requesty",
        model=rows[0]["model"],
        answered=dict(sum((Counter(row["answered"]) for row in rows), Counter())),
        runs=len(rows),
        passes=sum(row["passed"] for row in rows),
        p50_ms=percentile(times, 50),
        p95_ms=percentile(times, 95),
        requests_per_run=[row["requests"] for row in rows],
        request_count_method=COUNT,
    )


def integer(value):
    return type(value) is int and value >= 0


def elapsed(row):
    return (utc(row["ended_at"]) - utc(row["started_at"])) // timedelta(milliseconds=1)


def validate(row, stamp, index):
    # Closed fields and fixed string vocabularies also reject escaped private
    # values, header text, exception messages and absolute paths.
    require(
        set(row)
        == {
            "run",
            "started_at",
            "ended_at",
            "wall_ms",
            "passed",
            "stage",
            "error",
            "model",
            "answered",
            "attempt",
            "approved_by",
            "picture_bytes_received",
            "requests",
            "warm_requests",
            "card_requests",
            "tokens",
        }
    )
    for key in ("run", "wall_ms", "requests", "warm_requests", "card_requests"):
        require(integer(row[key]))
    for key in ("tokens", "picture_bytes_received"):
        require(row[key] is None or integer(row[key]))
    require(row["run"] == index and row["wall_ms"] == elapsed(row))
    require(row["requests"] == row["warm_requests"] + row["card_requests"])
    require(row["model"] in MODELS and row["approved_by"] in (ACTOR, None))
    require(type(row["answered"]) is dict and set(row["answered"]) <= {*MODELS, "other"})
    require(all(integer(n) and n for n in row["answered"].values()))
    require(sum(row["answered"].values()) <= row["requests"])
    parent = f"md02/{stamp}/run-{index}"
    suffix = row["attempt"].removeprefix(parent)
    require(row["attempt"].startswith(parent))
    require(not suffix or re.fullmatch(r"/attempts/[0-9a-f]{24}-card-1", suffix))
    if row["passed"] is True:
        require(row["stage"] is None and row["error"] is None)
        require(suffix and row["approved_by"] == ACTOR and row["picture_bytes_received"])
        require(row["card_requests"] and row["warm_requests"] and row["answered"])
    else:
        require(row["passed"] is False and row["stage"] in STAGES and row["error"] in ERRORS)


def check(folder, minimum):
    require(folder.name == datetime.strptime(folder.name, STAMP).strftime(STAMP))
    require(not folder.is_symlink())
    files = list(folder.iterdir())
    require({p.name for p in files} == {"runs.jsonl", "summary.json"})
    require(all(p.is_file() and not p.is_symlink() for p in files))
    lines = (folder / "runs.jsonl").read_bytes()
    require(lines.endswith(b"\n"))
    rows = [loads(line) for line in lines.splitlines()]
    require(len(rows) >= minimum > 0)
    for index, row in enumerate(rows, 1):
        validate(row, folder.name, index)
    saved = loads((folder / "summary.json").read_bytes())
    # Unlike dict equality, this distinguishes booleans, floats and integers.
    require(json.dumps(saved, sort_keys=True) == json.dumps(summary(rows), sort_keys=True))
    return saved


def usage(path):
    if not path.exists():
        return None
    meta = loads(path.read_bytes()).get("meta") or {}
    agent = meta.get("agentMeta") or {}
    data = agent.get("usage") or meta.get("usage") or {}
    for name in ("total", "totalTokens", "total_tokens"):
        if integer(data.get(name)):
            return data[name]
    parts = (
        data.get("input"),
        data.get("output"),
        data.get("cacheRead", 0),
        data.get("cacheWrite", 0),
    )
    if all(map(integer, parts)):
        return sum(parts)
    return None


def measurements(root, row):
    tokens, sent = [], []
    for folder in (root / "attempts").glob("*"):
        phase = "warm" if folder.name.endswith("-helper-1") else "card"
        path = folder / "model-requests.jsonl"
        if path.exists():
            for line in path.read_bytes().splitlines():
                request = loads(line)
                if (
                    request["method"] == "POST"
                    and request["path"] == "/chat/completions"
                    and request["verdict"] in ("pass", "upstream_error")
                ):
                    row[f"{phase}_requests"] += 1
                    row["requests"] += 1
                    sent.append(request)
        if phase == "card":
            require(re.fullmatch(r"[0-9a-f]{24}-card-1", folder.name))
            row["attempt"] = str(Path(row["attempt"]) / folder.relative_to(root))
            job = folder / "job.json"
            if job.exists():
                received = loads(job.read_bytes()).get("picture_bytes_received")
                if integer(received):
                    row["picture_bytes_received"] = received
        total = usage(folder / f"turn-{phase}.json")
        if total is not None:
            tokens.append(total)
    if tokens:
        row["tokens"] = sum(tokens)
    row["answered"] = answers(sent)
    if row["error"] is None:
        require(row["warm_requests"] and row["card_requests"] and row["answered"])


def verify(outcome, job, size, approved):
    from services.broker.helpers import origin_requests

    folder = Path(outcome.attempt)
    result = loads((folder / "summary.json").read_bytes())
    if any(err in ("TimeoutError", "TimeoutExpired", "OriginTimeout") for err in result["errors"]):
        raise TimeoutError
    require(outcome.error is None and outcome.fetched and outcome.card_bytes)
    require(approved == ACTOR and result["approved"] is True and result["errors"] == [])
    require(result["picture_allow_lines"] == 1)
    require(origin_requests(result["origin"], [HELPER]) - result["requests_before"] == 1)
    saved = loads((folder / "job.json").read_bytes())
    require(saved["job_id"] == result["job_id"] == f"card-{job.version}")
    require(saved["asset_sha256"] == job.asset_sha256 and saved["helper_id"] == HELPER)
    require(saved["picture_bytes_received"] == saved["picture_bytes_declared"] == size)
    card = result["cards"][-1]
    require(card["photo_sha256"] == job.asset_sha256)
    require(card["recipe_id"] == saved["recipe_id"] == TEMPLATE)
    require(card["card_sha256"] == result["card_sha256"] == sha256(outcome.card_bytes).hexdigest())


def attempt(settings, root, index, factory, drawing):
    from services.broker.helpers import Decision
    from services.evidence.collector import WORKER
    from services.ledger import Ledger
    from services.renderer_py.render import approved_recipe
    from services.worker.__main__ import SharedPictures
    from services.workshop.environment import CardRequest
    from services.workshop.service import _withdraw_origin

    row = dict(
        run=index,
        started_at=datetime.now(UTC).isoformat(),
        model=settings.model_route.model,
        answered={},
        approved_by=None,
        requests=0,
        warm_requests=0,
        card_requests=0,
        tokens=None,
        picture_bytes_received=None,
        attempt=str(root.relative_to(settings.config.evidence_root)),
        stage=None,
        error=None,
    )
    asset = secrets.token_hex(24)
    digest = sha256(drawing).hexdigest()

    def decide(request):
        approve = (
            request.helper == HELPER
            and request.method == "GET"
            and request.host == settings.config.picture_host
            and request.path == f"/p/{asset}"
            and request.binary == WORKER
        )
        if approve:
            row["approved_by"] = ACTOR
        return Decision(approve, ACTOR)

    stage = "setup"
    try:
        with ExitStack() as stack:
            root.mkdir(mode=0o700, parents=True)
            path = root / "ledger.db"
            origin = settings.config.origin_root
            stack.callback(_withdraw_origin, origin, asset)
            SharedPictures(origin).put(asset, drawing)
            ledger = stack.enter_context(closing(Ledger(path)))
            ledger.pin_recipe(
                TEMPLATE, digest, json.dumps(approved_recipe(TEMPLATE), sort_keys=True)
            )
            ledger.grant(digest)
            env = factory(secrets.token_hex(16), path, settings)
            stack.callback(env.teardown)
            stage = "boot"
            require(env.boot() == [HELPER])
            version = ledger.queue(TEMPLATE, [digest], ledger.revision)
            job = CardRequest(version, HELPER, TEMPLATE, asset, digest)
            stage = "card"
            outcome = env.make_card(job, decide)
            stage = "verify" if outcome.error is None else "card"
            verify(outcome, job, len(drawing), row["approved_by"])
            stage = "release"
            ledger.render(version, lambda _: outcome.card_bytes)
            ledger.collect(version)
            fence = ledger.authorize(version, ledger.revision)
            require(ledger.send(version, fence) == outcome.card_bytes)
            stage = "teardown"
    except (TimeoutError, subprocess.TimeoutExpired):
        row.update(stage=stage, error="timeout")
    except Exception:
        row.update(stage=stage, error="unverified" if stage == "verify" else "failed")
    row["ended_at"] = datetime.now(UTC).isoformat()
    row["wall_ms"] = elapsed(row)
    try:
        measurements(root, row)
    except Exception:
        if row["error"] is None:
            row.update(stage="records", error="unverified")
    row["passed"] = row["error"] is None
    return row


def run(settings, base, count, *, factory, stamp=None):
    from eval.run_cut_pair import scrub
    from tests.renderer.fixtures import snowman

    require(settings.helper_count == 1 and settings.model_route.provider_id == "requesty")
    require(settings.model_route.model in MODELS and count > 0)
    stamp = stamp or datetime.now(UTC).strftime(STAMP)
    require(stamp == datetime.strptime(stamp, STAMP).strftime(STAMP))
    folder = base / stamp
    folder.mkdir(mode=0o700, parents=True)
    private = settings.config.evidence_root
    drawing = snowman()
    with (folder / "runs.jsonl").open("x") as stream:
        for index in range(1, count + 1):
            root = private / "md02" / stamp / f"run-{index}"
            row = scrub(attempt(settings, root, index, factory, drawing), {}, str(private))
            validate(row, stamp, index)
            print(json.dumps(row), file=stream, flush=True)
            os.fsync(stream.fileno())
    rows = [loads(line) for line in (folder / "runs.jsonl").read_bytes().splitlines()]
    (folder / "summary.json").write_text(json.dumps(summary(rows), indent=2) + "\n")
    return folder


class MissingCounters(ValueError):
    """Live verification needs the origin's authenticated request counts."""


def worker_settings():
    from services.worker.__main__ import _credential, picture_admin_token
    from services.workshop.live import LiveSettings

    require(os.environ.get("SAY_UNCHEESE_ENVIRONMENT") == "live")
    require(os.environ.get("SAY_UNCHEESE_MODEL_ROUTE") == "requesty")
    if not os.environ.get("PICTURE_ADMIN_TOKEN"):
        # Load the origin's admin token exactly as the worker does (picture.env credential).
        try:
            os.environ["PICTURE_ADMIN_TOKEN"] = picture_admin_token()
        except ValueError as exc:
            raise MissingCounters("The worker needs authenticated picture counters.") from exc
    os.environ["REQUESTY_API_KEY"] = _credential("requesty-api-key")
    return replace(LiveSettings.from_env(), helper_count=1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--smoke", action="store_true", required=True)
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--min-runs", type=int, default=5)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--stamp")
    args = parser.parse_args()
    try:
        if args.check:
            folder = max(p for p in args.root.iterdir() if p.is_dir())
            require(args.stamp is None or args.stamp == folder.name)
            report = check(folder, args.min_runs)
        else:
            from services.workshop.live import LiveEnvironment

            folder = run(
                worker_settings(), args.root, args.runs, factory=LiveEnvironment, stamp=args.stamp
            )
            report = check(folder, args.runs)
    except MissingCounters:
        print("FAIL MD02 needs authenticated picture counters before starting a workshop")
        return 1
    except Exception:
        print("FAIL MD02 evidence or worker setup")
        return 1
    print(f"PASS MD02 evidence, {report['passes']} of {report['runs']} cards verified")
    return int(not args.check and report["passes"] != report["runs"])


if __name__ == "__main__":
    sys.exit(main())
