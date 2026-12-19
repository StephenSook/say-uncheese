"""Exercise the public API in memory, with the core scene's fake origin."""

import json
import secrets
import shutil
import subprocess
import sys
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime
from io import BytesIO
from threading import Event
from urllib.error import HTTPError
from urllib.parse import urlsplit

import pytest

import verify_evidence as base
from eval import run_core_scene as scene
from services.api.app import ApiApp
from services.api.session import Sessions
from services.evidence.run_folder import write_run
from services.ledger import Ledger
from services.renderer_py.render import approved_recipe, render
from services.workshop.config import Config
from services.workshop.service import Workshops
from tests.api.test_app import ORIGIN
from tests.eval.test_run_core_scene import ASSET, BOX, HOST, SHA, Product
from tests.workshop.doubles import RecordingEnvironment
from tests.workshop.test_service import HELPERS, PLAIN

SCRIPT = base.ROOT / "eval/run_takeback.py"


def stamp():
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%S.%fZ")


def visit(root, number, fault=""):
    from eval import run_takeback as runner

    root.mkdir(exist_ok=True)
    work = root / stamp()
    work.mkdir()
    product = Product(work, scene.drawing())
    plain = {name: render(approved_recipe(name)) for name in PLAIN}
    env = RecordingEnvironment(HELPERS, product.png, plain, [])
    config = Config(work / "origin", HOST, work / "rooms", approval_timeout=5)
    hold = Event()
    downloading = number == 1 and fault != "missed"
    if not downloading:
        hold.set()
    reads = [{}, {}]
    secrets_seen = []
    done = False

    def make(job, decide):
        def approve(draft):
            return decide(replace(draft, host=HOST, binary=scene.WORKER))

        answer = RecordingEnvironment.make_card(env, job, approve)
        assert hold.wait(8)
        return answer

    def withdraw(asset, origin, helpers, on_event):
        hold.set()
        events = [
            dict(event="takeback.committed", bindings={helpers[0]: BOX}),
            dict(event="policy.loaded", helper=helpers[0], version=77),
            dict(
                event="download.cut" if downloading else "download.none_open",
                helper=helpers[0],
                evidence=product.cut,
            ),
        ]
        now = datetime.now(UTC).isoformat()
        if fault == "closed":
            product.cut["before"] = product.cut["before"] | {"completed": 1}
        env.events = [row | dict(time=now) for row in events]
        result = RecordingEnvironment.take_back(env, asset, origin, helpers, on_event)
        folder = env.path.parent / "takeback"
        folder.mkdir()
        (folder / "events.jsonl").write_text("".join(json.dumps(r) + "\n" for r in result.events))
        if fault == "rebuild":
            with closing(Ledger(env.path)) as ledger:
                ledger.mark_failed(result_version := original(ledger)[0].version)
                failed.add(result_version)
        return result

    def transport(request, timeout):
        nonlocal done
        url = urlsplit(request.full_url)
        route = url.path.split("/")[-1]
        body = request.data or b""
        if fault == "timeout" and route == "takeback":
            raise TimeoutError(BOX)
        if route == "takeback":
            assert timeout == 480
        auth = request.get_header("Authorization")
        if auth:
            secrets_seen.append(auth.split()[1])
        fields = dict(
            REQUEST_METHOD=request.get_method(),
            PATH_INFO=url.path,
            QUERY_STRING=url.query,
            CONTENT_LENGTH=str(len(body)),
            CONTENT_TYPE=request.get_header("Content-type"),
            HTTP_AUTHORIZATION=auth,
            **{"wsgi.input": BytesIO(body)},
        )
        codes = []
        raw = b"".join(app(fields, lambda status, _: codes.append(int(status.split()[0]))))
        if route == "picture":
            secrets_seen.append(json.loads(raw)["asset_id"])
            tries = [{"status": 402}, {"status": 200}] if fault == "credit" else [{"status": 200}]
            (env.path.parent / "model-requests.jsonl").write_text(
                json.dumps(dict(tries=tries)) + "\n"
            )
        if route == "takeback":
            done = True
            if fault == "slow":
                raise HTTPError(request.full_url, 503, BOX, {}, BytesIO())
        if done and route == "events" and fault == "lost":
            raw = raw.replace(b"card.released", b"card.failed")
        if done and route == "receipt" and fault == "extra":
            raw = json.dumps(json.loads(raw) | {"debug": "internal-box"}).encode()
        if "/cards/" in url.path:
            assert request.get_method() == "GET"
            reads[done][route] = raw if codes[0] == 200 else None
        if codes[0] >= 400:
            raise HTTPError(request.full_url, codes[0], BOX, {}, BytesIO(raw))
        return BytesIO(raw)

    env.make_card = make
    env.take_back = withdraw
    if fault == "rebuild":
        failed = set()
        original = Ledger.pending

        def pending(ledger):
            jobs = original(ledger)
            return [job for job in jobs if job.version not in failed]

    with closing(Workshops(config, env.factory)) as service, pytest.MonkeyPatch.context() as patch:
        if fault == "rebuild":
            patch.setattr(Ledger, "pending", pending)
        app = ApiApp(service, Sessions(secrets.token_bytes(32)), ORIGIN)
        patch.setenv("SAY_UNCHEESE_EVIDENCE_ROOT", str(config.evidence_root))
        patch.setattr(
            scene, "installed_release", lambda: SHA if not done or fault != "build" else "b" * 40
        )
        patch.setattr(scene, "services_active", lambda: fault != "down")
        patch.setattr(scene._OPENER, "open", transport)

        def counters(_):
            return (
                product.admin(ASSET) if downloading and len(env.decisions) == 3 else {"helpers": {}}
            )

        admin = type("Admin", (), {"counters": staticmethod(counters), "token": BOX})()
        picture = scene.cp.Asset(
            HOST, ASSET, product.job.asset_sha256, len(product.png), admin, "/p/"
        )
        patch.setattr(
            scene, "assets", lambda _: (picture, replace(picture, asset_id="other-asset"))
        )
        try:
            code = runner.run(work, work.name, number)
        finally:
            hold.set()
        folder = work / "public" / work.name
        saved = {p.name: p.read_bytes() for p in folder.iterdir()}
        assert runner.run(work, work.name, number) != 0
        assert saved == {p.name: p.read_bytes() for p in folder.iterdir()}
        for value in [*secrets_seen, BOX, "internal-box", str(work), getattr(env, "wid", ASSET)]:
            assert value.encode() not in b"".join(saved.values())
        if not fault:
            assert code == 0, saved["attempts.jsonl"]
            assert base.verify_folder(folder, SHA) is None
            receipt = base.loads(saved["receipt.json"])
            assert reads[1].keys() == {r["card"] for r in receipt["cards"]}
            assert len(reads[0]) == 2 + receipt["S"]
            assert set(plain.values()) <= set(reads[0].values())
            assert (
                sum(v in plain.values() and reads[1][k] == v for k, v in reads[0].items())
                == receipt["U"]
                == 2
            )
            assert list(reads[1].values()).count(None) == receipt["N"]
    return code, folder


def check(path):
    return subprocess.run(
        [sys.executable, "-I", "-S", "-B", str(SCRIPT), "--check", str(path)],
        capture_output=True,
        text=True,
        cwd=path.parent,
    )


@pytest.fixture(scope="module")
def batch(tmp_path_factory):
    root = tmp_path_factory.mktemp("visits")
    out = root / "evidence"
    out.mkdir()
    for number in range(1, 4):
        _, folder = visit(root, number)
        shutil.copytree(folder, out / folder.name)
    return out


def test_counts(batch):
    result = check(batch)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == dict(
        attempts=3, passed=3, N=16, K=16, F=0, U=6, D=0, S=2, build=SHA
    )


def test_empty(tmp_path):
    assert check(tmp_path).returncode == 1


@pytest.mark.parametrize(
    "fault,reason",
    [
        ("missed", "case-not-reached"),
        ("timeout", "timeout"),
        ("credit", "model-credit"),
        ("build", "release-changed"),
        ("down", "service-down"),
        ("closed", "case-not-reached"),
    ],
)
def test_failed_attempt(tmp_path, fault, reason):
    code, folder = visit(tmp_path, 1, fault)
    row = base.loads((folder / "attempts.jsonl").read_bytes())
    assert row["number"] == 1 and row["case"] == "downloading"
    assert row["outcome"] == ("timeout" if fault == "timeout" else "fail")
    assert row["reason"] == reason
    assert code == (1 if fault in ("missed", "timeout", "closed") else 2)
    totals = json.loads(check(folder.parent).stdout)
    assert (totals["attempts"], totals["passed"]) == (1, 0)


def test_failed_rebuild_counts(tmp_path):
    code, folder = visit(tmp_path, 1, "rebuild")
    assert code == 0
    assert json.loads(check(folder.parent).stdout)["F"] == 1


@pytest.mark.parametrize(
    "fault",
    [
        "gap",
        "order",
        "build",
        "verifier",
        "count",
        "verdict",
        "late",
        "case",
        "summary",
        "bytes",
        "missing",
        "release",
        "finished",
        "disguised",
    ],
)
def test_refuse(batch, tmp_path, fault):
    from eval import run_takeback as runner

    out = tmp_path / "runs"
    out.mkdir()
    for i, folder in enumerate(sorted(batch.iterdir()), 1):
        if fault == "gap" and i == 2:
            continue
        run, records, data = base.read_folder(folder)
        receipt = base.loads(data["receipt.json"])
        attempt = base.loads(data["attempts.jsonl"])
        controls = base.loads(data["controls.json"])
        (proof,) = [r for r in records if r["event"] == "observation"]
        if i == 2:
            if fault == "order":
                attempt.update(case="all-made", scenario="takeback-all-made")
                run["scenario"] = attempt["scenario"]
            if fault == "build":
                run["build"] = attempt["build"] = "b" * 40
            if fault == "verifier":
                controls[0]["passed"] = False
            if fault == "count":
                receipt["K"] -= 1
            if fault == "verdict":
                (item,) = [c for c in receipt["cards"] if c["card"] == "c7"]
                assert item["state"] == "unchanged"
                item["state"] = "changed"
            if fault == "late":
                records.append(
                    dict(
                        layer="ledger",
                        source="ledger.db:events:999",
                        event="send",
                        revision=2,
                        version=receipt["rows"][0]["old_version_id"],
                        time_ms=None,
                    )
                )
            if fault == "bytes":
                proof["after"][next(iter(proof["before"]))] = "e" * 64
            if fault == "missing":
                proof["after"].popitem()
            if fault == "release":
                proof["released"] = []
            if fault == "disguised":
                run["complete"] = False
        if i == 1 and fault == "case":
            proof["download"]["completed"] = 1
        if i == 3 and fault == "finished":
            proof["finished"].pop()
        write_run(
            out / folder.name,
            records=records,
            receipt=receipt,
            controls=controls,
            attempts=[attempt],
            **{
                k: run[k]
                for k in ("build", "scenario", "started_at", "finished_at", "complete", "inputs")
            },
        )
    if fault == "summary":
        assert runner.report(out, summary=True) == 0
        assert check(out).returncode == 0
        path = out / "summary.json"
        path.write_text(json.dumps(base.loads(path.read_bytes()) | {"passed": 0}))
    assert check(out).returncode == 1


def test_limits():
    from eval import run_takeback as runner

    assert (runner.APPROVAL, scene.TAKEBACK_SECONDS, runner.RECEIPT) == (600, 480, 120)


@pytest.mark.parametrize("fault", ["slow", "extra"])
def test_receipt_after_takeback(tmp_path, fault):
    code, folder = visit(tmp_path, 1, fault)
    assert code == 0 and check(folder.parent).returncode == 0


def test_lost_release(tmp_path):
    code, folder = visit(tmp_path, 2, "lost")
    assert code == 1
    assert base.loads((folder / "attempts.jsonl").read_bytes())["reason"] == "case-not-reached"


def test_idle_wait(monkeypatch):
    from eval import run_takeback as runner

    states = [1, 1, 0]

    def status(url, timeout):
        assert url == "https://api.example.test/status.json"
        return BytesIO(json.dumps(dict(workshops_open=states.pop(0))).encode())

    monkeypatch.setattr(scene._OPENER, "open", status)
    monkeypatch.setattr(runner.time, "sleep", lambda _: None)
    monkeypatch.setattr(scene, "installed_release", lambda: SHA)
    monkeypatch.setattr(scene, "services_active", lambda: True)
    monkeypatch.setenv("SAY_UNCHEESE_PICTURE_HOST", HOST)
    monkeypatch.setenv("SAY_UNCHEESE_MODEL_ROUTE", "requesty")
    runner.wait_idle()
    assert not states
