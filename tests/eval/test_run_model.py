"""Exercise MD02 without a gateway, model or listener."""

import json
import os
import shutil
import subprocess
import sys
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from services.broker.openclaw_profile import DEFAULT_PROXY_PORT, requesty_route
from services.evidence.collector import WORKER
from services.workshop.environment import AccessRequest, CardOutcome
from tests.renderer.fixtures import snowman

ROOT = Path(__file__).resolve().parents[2]
MODEL = "nvidia/nemotron-3-ultra-550b-a55b"
BACKUP = "nebius/nvidia/nemotron-3-ultra-550b-a55b"
CLI = [sys.executable, "-B", "-I", str(ROOT / "eval/run_model.py")]
MARKER = "sk-" + "fake" * 10


def check(root, expected=0):
    result = subprocess.run(
        [*CLI, "--smoke", "--min-runs", "5", "--check"],
        cwd=root,
        capture_output=True,
        text=True,
    )
    assert MARKER not in result.stdout + result.stderr
    assert result.returncode == expected, result.stdout + result.stderr
    assert ("FAIL" if expected else "PASS") in result.stdout


def turn(folder, phase, count):
    folder.mkdir(parents=True)
    post = {"method": "POST", "path": "/chat/completions", "verdict": "pass"}
    first = post | {"tries": [{"model": MODEL, "status": 200}]}
    # The asked model refused, so the backup host gave this answer.
    backup = [{"model": MODEL, "status": 400}, {"model": BACKUP, "status": 200}]
    rows = [first] * (count - 1) + [post | {"tries": backup}]
    rows += [post | {"verdict": "image", "tries": []}, post | {"method": "GET"}]
    (folder / "model-requests.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    agent = {"model": MODEL, "usage": {"total": count * 10}}
    record = {"meta": {"agentMeta": agent}, "stderr": MARKER}
    (folder / f"turn-{phase}.json").write_text(json.dumps(record))


class FakeWorkshop:
    def __init__(self, wid, path, settings):
        self.root = path.parent
        self.settings = settings
        self.attempts = {}
        self.index = len(settings.opened) + 1
        settings.opened.append(wid)
        self.fault = settings.fault if self.index == 2 else ""

    def boot(self):
        turn(self.root / "attempts/stamp-helper-1", "warm", 2)
        if self.fault == "timeout":
            raise TimeoutError(MARKER)
        return ["helper-1"]

    def make_card(self, job, decide):
        self.settings.jobs.append(job)
        picture = self.settings.config.origin_root / "picture" / job.origin_id.encode().hex()
        data = picture.read_bytes()
        self.settings.drawings.append(data)
        path = "/p/" + job.origin_id
        if self.fault == "wrong":
            path += "-other"
        request = AccessRequest(
            "fake-request",
            job.helper,
            "GET",
            self.settings.config.picture_host,
            path,
            WORKER,
            "a" * 64,
        )
        decision = decide(request)
        self.settings.decisions.append(decision)
        folder = self.root / "attempts" / ("a" * 24 + "-card-1")
        self.attempts[job.helper] = folder
        turn(folder, "card", self.index)
        job_data = dict(
            job_id="card-1",
            helper_id=job.helper,
            asset_sha256=sha256(data).hexdigest(),
            recipe_id=job.template,
            picture_bytes_received=len(data),
            picture_bytes_declared=len(data),
        )
        if self.fault == "short":
            job_data["picture_bytes_received"] -= 1
        (folder / "job.json").write_text(json.dumps(job_data))
        card = dict(
            recipe_id=job.template,
            photo_sha256=job.asset_sha256,
            card_sha256=sha256(b"card").hexdigest(),
        )
        summary = dict(
            job_id="card-1",
            approved=decision.approve,
            errors=[],
            cards=[card],
            picture_allow_lines=1,
            origin={"helpers": {job.helper: {"requests": 1}}},
            requests_before=0,
            card_sha256=card["card_sha256"],
        )
        if self.fault == "failed":
            summary["errors"] = ["TimeoutExpired", MARKER]
        (folder / "summary.json").write_text(json.dumps(summary))
        if self.fault == "failed":
            return CardOutcome(None, False, "card_failed", str(folder))
        return CardOutcome(b"card", True, None, str(folder))

    def teardown(self):
        self.settings.closed.append(self.index)
        if self.fault == "cleanup":
            raise RuntimeError(MARKER)


def batch(tmp_path, count=5, fault=""):
    from eval import run_model

    settings = SimpleNamespace(
        config=SimpleNamespace(
            picture_host="pictures.example.test",
            origin_root=tmp_path / "private/pictures",
            evidence_root=tmp_path / "private/evidence",
        ),
        model_route=requesty_route(MODEL),
        helper_count=1,
        fault=fault,
        opened=[],
        jobs=[],
        closed=[],
        decisions=[],
        drawings=[],
    )
    root = tmp_path / "evidence/md02"
    folder = run_model.run(settings, root, count, factory=FakeWorkshop)
    rows = [json.loads(line) for line in (folder / "runs.jsonl").read_text().splitlines()]
    summary = json.loads((folder / "summary.json").read_text())
    return settings, folder, rows, summary


def test_five_fresh_workshops(tmp_path):
    settings, folder, rows, summary = batch(tmp_path)
    assert len(set(settings.opened)) == len(settings.jobs) == len(rows) == 5
    assert settings.closed == [1, 2, 3, 4, 5]
    assert settings.drawings == [snowman()] * 5
    assert not any(p.suffix != ".gone" for p in (settings.config.origin_root / "picture").iterdir())
    assert all(d.approve and d.by == "test-fixture:md02" for d in settings.decisions)
    assert summary["runs"] == summary["passes"] == 5
    assert summary["requests_per_run"] == [3, 4, 5, 6, 7]
    assert [r["tokens"] for r in rows] == [30, 40, 50, 60, 70]
    # One backup answer in each warm and each card turn.
    assert [r["answered"] for r in rows] == [{MODEL: n, BACKUP: 2} for n in range(1, 6)]
    assert summary["model"] == MODEL
    assert summary["answered"] == {MODEL: 15, BACKUP: 10}
    for row in rows:
        assert row["model"] == MODEL and row["approved_by"] == "test-fixture:md02"
        assert row["picture_bytes_received"] == len(snowman())
        assert (settings.config.evidence_root / row["attempt"] / "job.json").is_file()
    assert all(MARKER not in file.read_text() for file in folder.iterdir())
    check(tmp_path)


@pytest.mark.parametrize("fault", ["timeout", "failed", "short", "wrong", "cleanup"])
def test_keeps_failure_without_retry(tmp_path, fault):
    settings, folder, rows, summary = batch(tmp_path, fault=fault)
    assert summary["passes"] == 4 and summary["runs"] == 5
    assert len(settings.opened) == len(settings.closed) == len(rows) == 5
    assert len(settings.jobs) == (4 if fault == "timeout" else 5)
    assert rows[1]["stage"] and rows[1]["error"]
    assert rows[1]["requests"] == (2 if fault == "timeout" else 4)
    if fault in ("timeout", "failed"):
        assert rows[1]["error"] == "timeout"
    if fault == "wrong":
        assert not settings.decisions[1].approve
    assert MARKER not in (folder / "runs.jsonl").read_text()
    check(tmp_path)


def test_an_error_answer_names_no_model(tmp_path):
    from eval.run_model import answers

    asked = {"model": MODEL, "status": 400}
    assert answers([{"tries": [asked, {"model": BACKUP, "status": 503}]}]) == {}
    assert answers([{"tries": [asked, {"model": BACKUP, "status": None}]}]) == {}
    assert answers([{"tries": [asked, {"model": "other", "status": 200}]}]) == {"other": 1}
    # A row with no list of tries cannot say who answered, so it must not pass.
    with pytest.raises(KeyError):
        answers([{}])


def test_known_models_are_the_product_defaults(monkeypatch):
    from eval.run_model import MODELS
    from services.workshop.live import _hosted_fallbacks

    monkeypatch.delenv("SAY_UNCHEESE_HOSTED_FALLBACKS", raising=False)
    assert MODELS == (MODEL, *_hosted_fallbacks())


def test_nearest_rank_includes_slowest():
    from eval.run_model import percentile

    # Rank 5 of 5, then rank 19 of 20.
    assert percentile([12, 1, 99, 6, 3], 95) == 99
    assert percentile(list(range(20, 0, -1)), 95) == 19
    assert percentile([12, 1, 99, 6, 3], 50) == 6


def test_four_is_too_few(tmp_path):
    batch(tmp_path, count=4)
    check(tmp_path, 1)


def test_newest_empty_folder_wins(tmp_path):
    _, folder, _, _ = batch(tmp_path)
    folder.with_name("99991231T235959.999999Z").mkdir()
    check(tmp_path, 1)


@pytest.mark.parametrize(
    "damage",
    [
        "field",
        "summary",
        "run_key",
        "summary_key",
        "nested",
        "bool",
        "duplicate",
        "smoke",
        "answered_model",
        "answered_count",
        "answered_none",
        "asked_model",
    ],
)
def test_rejects_damage(tmp_path, damage):
    _, folder, rows, summary = batch(tmp_path)
    if damage == "field":
        del rows[-1]["started_at"]
    elif damage == "summary":
        summary["p95_ms"] += 1
    elif damage == "run_key":
        rows[1]["attempt"] = MARKER
    elif damage == "summary_key":
        summary["note"] = MARKER
    elif damage == "nested":
        (folder / "extra").mkdir()
        (folder / "extra/log").write_text(MARKER)
    elif damage == "bool":
        rows[0]["run"] = True
    elif damage == "duplicate":
        rows[-1] = rows[0]
    elif damage == "answered_model":
        rows[0]["answered"] = {MARKER: 3}
    elif damage == "answered_count":
        rows[0]["answered"] = {MODEL: rows[0]["requests"] + 1}
    elif damage == "answered_none":
        rows[0]["answered"] = {}
    elif damage == "asked_model":
        rows[0]["model"] = BACKUP
    else:
        summary["smoke"] = False
    (folder / "runs.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    (folder / "summary.json").write_text(json.dumps(summary))
    check(tmp_path, 1)


def test_worker_setup_uses_systemd_and_fails_without_origin_access(tmp_path, monkeypatch):
    from eval import run_model
    from services.worker import __main__ as worker
    from services.workshop import live

    requested = []

    def credential(name):
        requested.append(name)
        return MARKER

    monkeypatch.setattr(worker, "_credential", credential)
    monkeypatch.setattr(live, "_build_id", lambda _: "b" * 40)
    monkeypatch.delenv("PICTURE_ADMIN_TOKEN", raising=False)
    monkeypatch.setenv("REQUESTY_API_KEY", "")
    # The eval must run on the product's own default, so a bad default fails here too.
    monkeypatch.delenv("SAY_UNCHEESE_MODEL_PROXY_PORT", raising=False)
    monkeypatch.delenv("SAY_UNCHEESE_HELPER_COUNT", raising=False)
    monkeypatch.setenv("SAY_UNCHEESE_MODEL_ROUTE", "requesty")
    monkeypatch.setenv("SAY_UNCHEESE_ENVIRONMENT", "live")
    monkeypatch.setenv("SAY_UNCHEESE_ORIGIN_ROOT", str(tmp_path / "origin"))
    monkeypatch.setenv("SAY_UNCHEESE_EVIDENCE_ROOT", str(tmp_path / "private"))
    monkeypatch.setenv("SAY_UNCHEESE_PICTURE_HOST", "pictures.example.test")
    monkeypatch.setenv("SAY_UNCHEESE_BACKGROUND_HOST", "backgrounds.example.test")
    monkeypatch.setenv("SAY_UNCHEESE_PICTURE_ADMIN", "http://127.0.0.1:8090")
    with pytest.raises(ValueError, match="picture|origin"):
        run_model.worker_settings()

    # On the VM the token is not in the environment: read it from picture.env like the worker.
    def from_files(name):
        requested.append(name)
        return "PICTURE_ADMIN_TOKEN=" + "f" * 32 + "\n" if name == "picture.env" else MARKER

    monkeypatch.setattr(worker, "_credential", from_files)
    requested.clear()
    run_model.worker_settings()
    assert requested == ["picture.env", "requesty-api-key"]
    assert os.environ["PICTURE_ADMIN_TOKEN"] == "f" * 32
    monkeypatch.setattr(worker, "_credential", credential)
    monkeypatch.setenv("PICTURE_ADMIN_TOKEN", "fixture" * 5)
    requested.clear()
    settings = run_model.worker_settings()
    assert requested == ["requesty-api-key"]
    assert settings.helper_count == 1
    assert settings.model_route == requesty_route(MODEL)
    assert settings.model_proxy_port == DEFAULT_PROXY_PORT
    assert "SAY_UNCHEESE_MODEL_PROXY_PORT" not in os.environ


def test_usage_partial_and_unavailable(tmp_path):
    from eval.run_model import usage

    path = tmp_path / "turn-card.json"
    path.write_text(json.dumps({"meta": {"agentMeta": {"usage": {"input": 12}}}}))
    assert usage(path) is None
    path.write_text(json.dumps({"meta": {"agentMeta": {"usage": {"total": True}}}}))
    assert usage(path) is None
    path.write_text(
        json.dumps({"meta": {"agentMeta": {"usage": {"input": 12, "output": 3, "cacheRead": -1}}}})
    )
    assert usage(path) is None


def test_setup_names_missing_counters_without_starting(tmp_path):
    result = subprocess.run(
        [*CLI, "--smoke"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env={"SAY_UNCHEESE_MODEL_ROUTE": "requesty", "SAY_UNCHEESE_ENVIRONMENT": "live"},
    )
    assert result.returncode == 1
    assert "picture counters" in result.stdout
    assert not (tmp_path / "evidence").exists()


@pytest.mark.parametrize(
    ("code", "transfer", "expected"),
    [(0, "", 0), (7, "", 7), (0, "empty", 1), (0, "scp", 42), (0, "stale", 1)],
)
def test_iap_wrapper(tmp_path, code, transfer, expected):
    script = tmp_path / "deploy/run_model.sh"
    script.parent.mkdir()
    source = ROOT / "deploy/run_model.sh"
    assert source.is_file(), "missing MD02 wrapper"
    shutil.copyfile(source, script)
    (tmp_path / "eval").mkdir()
    for path in ("eval/run_model.py", "verify_evidence.py"):
        shutil.copyfile(ROOT / path, tmp_path / path)
    fake = (ROOT / "deploy/tests/fake_infra_gcloud.py").read_text()
    for name in ("gcloud", "sudo"):
        tool = tmp_path / name
        tool.write_text(f"#!{sys.executable} -B\n" + fake.replace("su-infra-", "su-md02-"))
        tool.chmod(0o755)

    prefix = tmp_path / "prefix"
    unit = Path("deploy/systemd/say-uncheese-worker.service")
    service = prefix / "app" / unit
    service.parent.mkdir(parents=True)
    service.write_text(
        (ROOT / unit).read_text().replace("/opt/say-uncheese/app", str(prefix / "app"))
    )
    _, records, _, _ = batch(tmp_path / "fixture")
    if transfer == "stale":
        future = tmp_path / "evidence/md02/99991231T235959.999999Z"
        future.mkdir(parents=True)
        for path in records.iterdir():
            (future / path.name).write_text(path.read_text().replace(records.name, future.name))
        check(tmp_path)
        (records / "summary.json").write_text("{}")
    binary = prefix / "venv/bin/python"
    binary.parent.mkdir(parents=True)
    binary.write_text(f"""#!{sys.executable} -B
import sys
from pathlib import Path
args = sys.argv[1:]
assert args[:4] == ["-I", "-B", "eval/run_model.py", "--smoke"]
assert args[args.index("--runs")+1] == "5"
assert not sys.stdin.read()
stamp = args[args.index("--stamp")+1]
folder = Path(args[args.index("--root")+1]) / stamp
folder.mkdir()
records = Path({str(records)!r})
for source in records.iterdir():
    (folder / source.name).write_text(source.read_text().replace(records.name, stamp))
(folder / "private.txt").write_text("must stay on worker")
sys.exit({code})
""")
    binary.chmod(0o755)
    result = subprocess.run(
        ["bash", script, "test-worker"],
        capture_output=True,
        text=True,
        timeout=15,
        env={
            "FAKE_VM": str(tmp_path),
            "FAIL_TRANSFER": transfer,
            "PATH": f"{tmp_path}:{Path(sys.executable).parent}:{os.environ['PATH']}",
        },
    )
    assert result.returncode == expected, result.stderr + result.stdout
    args = json.loads((tmp_path / "units").read_text())
    # Both credentials load exactly as the worker unit loads them: the picture admin
    # token is needed for the origin counters, and no value ever reaches an argument.
    assert [a for a in args if "Credential" in a] == [
        "--property=LoadCredential=requesty-api-key:/etc/say-uncheese/credentials/requesty-api-key",
        "--property=LoadCredential=picture.env:/etc/say-uncheese/picture.env",
    ]
    assert "--property=EnvironmentFile=/etc/say-uncheese/worker.env" in args
    assert "--property=User=uncheese-gw" in args
    assert "--property=ProtectSystem=strict" in args
    assert "--property=CapabilityBoundingSet=" in args
    assert all("REQUESTY_API_KEY" not in arg and "PICTURE_ADMIN_TOKEN" not in arg for arg in args)
    calls = [json.loads(line) for line in (tmp_path / "calls").read_text().splitlines()]
    assert all("--tunnel-through-iap" in command for command in calls)
    if not transfer:
        check(tmp_path)
        assert [c[1] for c in calls] == ["ssh", "scp", "ssh"]
