"""Exercise the public workflow with fake transports and a real saved folder."""

import json
import subprocess
import sys
from contextlib import closing, contextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from hashlib import sha256
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

import verify_evidence as base
from eval import core_scene
from eval import run_cut_pair as cp
from services.api.images import validate_png
from services.evidence.collector import WORKER
from services.ledger import Ledger
from tests.eval.core_scene_folders import PAIR, refusal
from tests.evidence.test_facts import HASH, HOST
from tests.renderer.fixtures import snowman

STAMP = "fixture"
SHA = "a" * 40
ASSET = "drawing-" + "a" * 24
OTHER = "control-" + "b" * 24
BACKGROUND = "plain-" + "c" * 24
WID = "w" * 22
BOX = "workshop-box"
HELPER = "helper-1"
SESSION = "fixture-" + "x" * 40
OPEN = cp.EMPTY | dict(requests=1, bytes_sent=8192)
AFTER = OPEN | dict(bytes_sent=16384, closed_first="client", closed_client=1)
PACE = dict(chunk_size=2048, delay=0.5, max_transfer_seconds=20)


def dump(path, value):
    path.write_text(json.dumps(value))


def save_job(path, job, received, size):
    dump(
        path / "job.json",
        asdict(job)
        | dict(
            picture_path=job.picture_path,
            picture_bytes_received=received,
            picture_bytes_declared=size,
        ),
    )


class Product:
    """The worker writes its job and summary only when the API takes the picture back."""

    def __init__(self, root, png):
        self.room = root / "tmp-room"
        self.attempt = self.room / "attempts/abc-card-1"
        self.attempt.mkdir(parents=True)
        self.png = png
        self.calls = []
        self.helpers = [HELPER, "helper-2"]
        self.before = OPEN
        self.received = 6144
        self.fetching = False
        self.done = False
        self.job = cp.CardJob(
            "card-1", HELPER, "agent:main:" + HELPER, ASSET, sha256(png).hexdigest(), "globe-v1"
        )
        self.pair = base.loads(PAIR.read_bytes())
        self.cut = self.pair["push"]["cut"]["evidence"]
        self.cut.update(helper_id=HELPER, host=HOST, size=len(png), before=OPEN, after=AFTER)
        self.cut["deny"].update(host=HOST, sandbox_host=HOST)
        self.load = self.cut["load"]["time_ms"]
        self.bg = self.pair["push"]["background_fetch"]
        self.bg.update(
            url="https://backgrounds.example.test/b/" + BACKGROUND, bytes=16384, length=16384
        )

    def admin(self, asset):
        if asset == BACKGROUND:
            row = (OPEN | dict(completed=1, bytes_sent=self.bg["bytes"])) if self.done else OPEN
            helpers = {HELPER: row} if self.fetching else {}
        else:
            assert asset == ASSET
            helpers = {HELPER: AFTER if self.done else self.before}
        return PACE | dict(helpers=helpers)

    def execute(self, sandbox, *args, **kwargs):
        assert sandbox == BOX
        if args == ("uname", "-n"):
            return SimpleNamespace(stdout="abcdef012345", returncode=0)
        assert args == ("python3", "-B", cp.SANDBOX_FETCH, self.bg["url"], HELPER)
        self.fetching = True
        return SimpleNamespace(returncode=0, stdout=json.dumps(self.bg))

    def events(self):
        items = [("workshop.ready", dict(helpers=self.helpers))]
        for i, h in enumerate(self.helpers):
            items.append(
                (
                    "card.queued",
                    dict(helper=h, template="globe-v1", picture=True, card=f"c{1 + 2 * i}"),
                )
            )
            items.append(
                (
                    "access.requested",
                    dict(
                        helper=h,
                        request=f"request{i}",
                        method="GET",
                        host=HOST,
                        path="/p/" + ASSET,
                        binary=WORKER,
                    ),
                )
            )
        return b"".join(
            json.dumps(dict(name=name, data=data, seq=i)).encode() + b"\n"
            for i, (name, data) in enumerate(items, 1)
        )

    def open(self, request, timeout):
        assert timeout > 0
        prefix = "https://api.example.test/v1/workshops"
        assert request.full_url.startswith(prefix)
        path = request.full_url[len(prefix) :]
        if not path:
            assert request.method == "POST"
            result = dict(workshop_id=WID, token=SESSION)
        else:
            assert request.get_header("Authorization") == "Bearer " + SESSION
            assert path.startswith("/" + WID + "/")
            route = path.split("/")[2].split("?")[0]
            self.calls.append(route)
            assert request.method == ("GET" if route in ("events", "receipt") else "POST")
            if route == "picture":
                assert (
                    request.data == self.png and request.get_header("Content-type") == "image/png"
                )
                dump(self.room / "teardown.json", dict(workshop=WID, origin=ASSET))
                result = dict(asset_id=ASSET)
            elif route == "grant":
                dump(
                    self.attempt / "approvals.jsonl",
                    dict(event="start", sandbox=BOX, picture_path="/p/" + ASSET),
                )
                result = dict(granted=True)
            elif route == "events":
                return BytesIO(self.events())
            elif route == "approve":
                index = self.calls.count("approve") - 1
                assert json.loads(request.data) == dict(request=f"request{index}")
                result = dict(approved=True)
            elif route == "takeback":
                assert self.calls.count("approve") == len(self.helpers)
                assert self.fetching and (self.attempt / "pre-push/job.json").exists()
                self.done = True
                self.complete()
                result = dict(status="complete", revision=2)
            else:
                assert route == "receipt" and self.done
                result = self.receipt
        return BytesIO(json.dumps(result).encode())

    def complete(self):
        job = self.job
        save_job(self.attempt, job, self.received, len(self.png))
        if self.received is None:
            path = self.attempt / "job.json"
            data = json.loads(path.read_bytes())
            del data["picture_bytes_received"]
            dump(path, data)
        summary = dict(job_id=job.job_id, sandbox=BOX, ledger_version=1, errors=["no card"])
        dump(self.attempt / "summary.json", summary | dict(reply="CUT", private=SESSION))
        with closing(
            Ledger(self.room / "ledger.db", verify_release=lambda _, data: data)
        ) as ledger:
            ledger.pin_recipe(job.recipe_id, job.asset_sha256, "{}")
            rev = ledger.grant(job.asset_sha256)
            old = ledger.queue(job.recipe_id, [job.asset_sha256], rev)
            ledger.queue("tag-v1", [], rev)
            change = ledger.take_back(job.asset_sha256)
            (new,) = change.replacements
            ledger.render(new, lambda _: b"fixture")
            ledger.collect(new)
            ledger.send(new, ledger.authorize(new, change.revision))
            self.receipt = dict(
                state="done", takeback="complete", **ledger.accounting(job.asset_sha256, 2)
            )
        summary.update(layer="app", event="ledger", source="summary.json", time_ms=None)
        end = int(self.bg["ended"] * 1000) + 1
        fetch = dict(
            helper_id=HELPER,
            host=HOST,
            path=job.picture_path,
            load=self.cut["load"],
            before=OPEN,
            after=AFTER,
            deny=dict(
                layer="openshell_network",
                event="deny",
                origin="sandbox",
                host=HOST,
                source="ocsf-events.json:8",
                time_ms=end + 1,
            ),
        )
        grant = refusal(BOX, HOST, summary, 2, end + 2)
        rows = []

        def event(name, ms, **fields):
            rows.append(
                dict(
                    event=name,
                    workshop=WID,
                    asset=job.asset_sha256,
                    revision=2,
                    time=datetime.fromtimestamp(ms / 1000, UTC).isoformat(),
                    **fields,
                )
            )

        event("takeback.committed", self.load - 3, bindings={HELPER: BOX, "helper-2": "other"})
        event("origin.closed_to_new_requests", self.load - 2, origin_id=ASSET)
        event("policy.loaded", self.load + 1, helper=HELPER, version=77)
        event("download.cut", end, helper=HELPER, evidence=self.cut)
        event("fetch.denied", end + 4, helper=HELPER, evidence=fetch)
        event("regrant.refused", end + 5, helper=HELPER, evidence=grant)
        event(
            "card.replacement_verified",
            end + 6,
            helper=HELPER,
            evidence=dict(failed_originals=[old], verified_replacements=[new]),
        )
        event("picture.purged", end + 7, origin_id=ASSET)
        event("receipt.ready", end + 8, status="complete")
        folder = self.room / "takeback"
        folder.mkdir()
        (folder / "events.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))

    def withhold(self, runner, *, arm, picture, background, **kwargs):
        assert self.done and runner == "runner" and arm == "withhold"
        assert picture.asset_id == OTHER and picture.data_sha256 == self.job.asset_sha256
        row = self.pair["withhold"]
        helper = row["helper_id"]
        attempt = self.room / "control"
        attempt.mkdir()
        job = cp.CardJob(
            row["job_id"], helper, "agent:main:control", OTHER, self.job.asset_sha256, "globe-v1"
        )
        save_job(attempt, job, len(self.png), len(self.png))
        row.update(
            attempt=str(attempt),
            helper_bytes=len(self.png),
            picture_before=OPEN,
            picture_after=OPEN | dict(bytes_sent=len(self.png), completed=1),
            pace=PACE,
            background_before=cp.EMPTY,
            background_fetch=self.bg,
            background_after=OPEN | dict(completed=1, bytes_sent=background.size),
        )
        row["cut"]["evidence"].update(
            host=HOST, helper_id=helper, before=OPEN, after=row["picture_after"]
        )
        return cp.ArmRecord(**row)


@pytest.fixture
def case(tmp_path, monkeypatch):
    from eval import run_core_scene as scene

    product = Product(tmp_path, scene.drawing())
    monkeypatch.setenv("SAY_UNCHEESE_EVIDENCE_ROOT", str(tmp_path))
    monkeypatch.setattr(scene, "installed_release", lambda: SHA)
    monkeypatch.setattr(scene, "services_active", lambda: True)
    monkeypatch.setattr(scene._OPENER, "open", product.open)
    gw = Mock(evidence=product.room / "gateway")
    gw.exec.side_effect = product.execute
    gw.run.return_value.stdout = "Phase: Ready"
    prior = product.load - 100
    gw.logs.return_value = (
        f"[{prior // 1000}.{prior % 1000:03}] [sandbox] [OCSF ] [ocsf] "
        "CONFIG:LOADED [INFO] Acknowledged initial policy revision"
    )
    gw.supervisor_ocsf_events.return_value = [
        dict(
            class_name="Device Config State Change",
            state="Loaded",
            time=prior,
            unmapped=dict(policy_hash=HASH),
        )
    ]
    monkeypatch.setattr(scene, "product_gateway", lambda *args: gw)
    admin = SimpleNamespace(counters=product.admin, token="z" * 32)
    picture = cp.Asset(HOST, OTHER, product.job.asset_sha256, len(product.png), admin, "/p/")
    bg = cp.Asset(
        "backgrounds.example.test", BACKGROUND, "c" * 64, product.bg["bytes"], admin, "/b/"
    )
    monkeypatch.setattr(scene, "assets", lambda work: (picture, bg))

    @contextmanager
    def stack(work, picture, background):
        yield "runner", work / "policy", work / "ledger"

    monkeypatch.setattr(scene, "control_stack", stack)
    monkeypatch.setattr(cp, "run_arm", product.withhold)
    product.run = lambda stage: scene.step(tmp_path, STAMP, stage)
    product.out = tmp_path / "public" / STAMP
    product.scene = scene
    return product


def test_public_run(case):
    with (
        Image.open(BytesIO(validate_png(case.png))) as actual,
        Image.open(BytesIO(snowman())) as src,
    ):
        assert actual.tobytes() == src.tobytes()
    assert case.run("push") == case.run("withhold") == case.run("finish") == 0
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            "-I",
            str(base.ROOT / "eval/core_scene.py"),
            "--verify",
            str(case.out),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout
    assert "ok attempts" in result.stdout
    run, rows, data = base.read_folder(case.out)
    assert run["build"] == SHA
    pair = core_scene.Scene(case.out).pair
    assert pair["helper_bytes"] == dict(push=case.received, withhold=len(case.png))
    assert pair["helper_bytes_source"] == "helper_reported"
    assert pair["background_started_by"] == "harness"
    assert pair["evidence"]["push"]["job_id"] == case.job.job_id
    assert pair["evidence"]["push"]["pushed_version"] == 77
    assert pair["evidence"]["push"]["push_output"]["status"] == "complete"
    assert len(data["attempts.jsonl"].splitlines()) == 1
    assert any(r.get("policy_version") == 77 for r in rows)
    for secret in (SESSION, ASSET, OTHER, BACKGROUND, WID, str(case.room)):
        assert secret.encode() not in b"".join(data.values())


@pytest.mark.parametrize("before", [OPEN | dict(bytes_sent=0), OPEN | dict(completed=1), "full"])
def test_refuse_closed_or_empty(case, before, monkeypatch):
    case.before = OPEN | dict(bytes_sent=len(case.png)) if before == "full" else before
    monkeypatch.setattr(cp, "_wait", lambda predicate, *args, **kwargs: predicate())
    assert case.run("push") != 0
    assert "takeback" not in case.calls
    assert json.loads((case.out / "attempts.jsonl").read_bytes())["outcome"] != "pass"


def test_missing_worker_count(case):
    case.received = None
    assert case.run("push") != 0
    assert case.done


def test_different_control_build(case, monkeypatch):
    assert case.run("push") == 0
    monkeypatch.setattr(case.scene, "installed_release", lambda: "b" * 40)
    assert case.run("withhold") != 0


def test_stopped_service(case, monkeypatch):
    assert case.run("push") == case.run("withhold") == 0
    monkeypatch.setattr(case.scene, "services_active", lambda: False)
    assert case.run("finish") != 0
    assert any(core_scene.verify(case.out).values())


def test_no_second_uncut_attempt(case):
    assert case.run("push") == case.run("withhold") == case.run("finish") == 0
    previous = base.read_folder(case.out)
    assert case.run("push") != 0
    assert base.read_folder(case.out) == previous and case.calls.count("grant") == 1


def test_nested_token_and_home_path(case):
    case.cut["load"]["message"] = "Bearer " + SESSION + " /home/fixture/private"
    assert case.run("push") != 0
    for path in case.out.iterdir():
        assert SESSION.encode() not in path.read_bytes() and b"/home/" not in path.read_bytes()


def test_release_marker_and_real_directory(tmp_path, monkeypatch):
    from eval import run_core_scene as scene

    release = tmp_path / "releases" / SHA
    release.mkdir(parents=True)
    (release / "RELEASE").write_text(SHA + "\n")
    app = tmp_path / "app"
    app.symlink_to(release)
    monkeypatch.setattr(scene, "APP", app)
    monkeypatch.setattr(scene, "ROOT", release)
    monkeypatch.chdir(app)
    assert scene.installed_release() == SHA
    with pytest.raises(TypeError):
        scene.installed_release("b" * 40)
    (release / "RELEASE").write_text("b" * 40)
    with pytest.raises(ValueError):
        scene.installed_release()


def test_background_rule_is_scoped_to_the_new_room(case):
    assert case.run("push") == 0
    policy = case.room / "core-scene.yaml"
    assert policy.read_text().endswith(cp.CONTROL_RULE.format(host="backgrounds.example.test"))


def test_record_known_token_without_leaking_it(case):
    case.cut["load"]["extra"] = SESSION
    assert case.run("push") == 0
    saved = (case.out.parent.parent / "push.json").read_text()
    assert "<session>" in saved and SESSION not in saved
    assert (case.out.parent.parent / "attempt.json").exists()


def test_native_load_with_different_log_offsets_is_one_event(case, monkeypatch):
    collect = case.scene.collect

    def moved(attempt):
        records = collect(attempt)
        if attempt == case.attempt:
            records.append(case.cut["load"] | {"sandbox_source": "sandbox-logs.txt:101"})
        return records

    monkeypatch.setattr(case.scene, "collect", moved)
    assert case.run("push") == case.run("withhold") == case.run("finish") == 0
    assert not any(core_scene.verify(case.out).values())


def test_repeated_control_never_launches_again(case, monkeypatch):
    run = Mock(side_effect=case.withhold)
    monkeypatch.setattr(cp, "run_arm", run)
    assert case.run("push") == case.run("withhold") == 0
    assert case.run("withhold") != 0
    assert run.call_count == 1


def test_failure_identifies_step_without_private_exception(case, monkeypatch):
    def fail(*args, **kwargs):
        raise TimeoutError(SESSION)

    monkeypatch.setattr(cp, "read_prior_load", fail)
    assert case.run("push") != 0
    data = (case.out / "attempts.jsonl").read_text()
    assert SESSION not in data
    row = json.loads(data)
    assert row["outcome"] == "timeout" and row["build"] == SHA
