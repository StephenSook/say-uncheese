"""Exercise the public workflow with fake transports and a real saved folder."""

import json
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import asdict, fields
from datetime import UTC, datetime
from hashlib import sha256
from io import BytesIO
from pathlib import Path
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
from services.workshop.live_facts import SCENE_BACKGROUND_DONE, LiveFacts
from services.workshop.service import _HELPERS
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
FIXTURES = Path(__file__).resolve().parents[1] / "evidence/fixtures"
LOAD = base.loads(PAIR.read_bytes())["push"]["cut"]["evidence"]["load"]["time_ms"]
AFTER = OPEN | dict(bytes_sent=16384, closed_first="client", closed_client=1, closed_ms=LOAD + 50)
PACE = dict(chunk_size=2048, delay=0.5, max_transfer_seconds=20, hold_seconds=15)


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


def save_call(path, job, load, result="CUT\n\n(Command exited with code 8)"):
    """The helper's command, its answer and the two lines OpenShell wrote for its download."""
    call, answer = map(json.loads, (FIXTURES / "transcript.jsonl").read_bytes().splitlines()[6:8])
    call["created_at"], answer["created_at"] = load - 40, load + 60
    (block,) = call["event"]["message"]["content"]
    block["arguments"]["command"] = (
        f"python3 /sandbox/workspace/.openclaw/sandbox-skills/skills/make-card/make_card.py"
        f" --job {job.job_id} --recipe {job.recipe_id}"
    )
    message = answer["event"]["message"]
    message["content"][0]["text"] = result
    message["details"]["exitCode"] = 8
    (path / "transcript.jsonl").write_text(json.dumps(call) + "\n" + json.dumps(answer) + "\n")
    text = json.dumps(json.loads((FIXTURES / "ocsf-events.json").read_bytes())[2:4])
    old = json.loads((FIXTURES / "job.json").read_bytes())["picture_path"]
    events = json.loads(text.replace(old, job.picture_path).replace("pictures.example.test", HOST))
    events[0]["time"], events[1]["time"] = load - 20, load - 19
    dump(path / "ocsf-events.json", events)


class Product:
    """The worker writes its job and summary only when the API takes the picture back."""

    def __init__(self, root, png):
        self.room = root / "tmp-room"
        self.attempt = self.room / "attempts/abc-card-1"
        self.attempt.mkdir(parents=True)
        self.png = png
        self.calls = []
        self.waits = {}
        self.helpers = [HELPER, "helper-2"]
        self.before = OPEN
        self.received = 6144
        self.answer = "CUT\n\n(Command exited with code 8)"
        self.fetching = False
        self.done = False
        self.state = "granting"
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
        self.waits[request.full_url.rsplit("/", 1)[-1]] = timeout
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
                # Like the worker, save the cut only after the harness marks the background
                # download done. The harness must write it while this call is still waiting.
                marker = self.room / SCENE_BACKGROUND_DONE
                for _ in range(500):
                    if marker.is_file():
                        break
                    time.sleep(0.01)
                assert marker.is_file(), "no background marker while the take-back waits"
                self.done = True
                self.complete()
                result = dict(status="complete", revision=2)
            elif route == "receipt" and not self.done:
                result = dict(state=self.state)
            else:
                assert route == "receipt"
                result = self.receipt
        return BytesIO(json.dumps(result).encode())

    def complete(self):
        job = self.job
        save_job(self.attempt, job, self.received, len(self.png))
        save_call(self.attempt, job, self.load, self.answer)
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
                message=f"Transparent TCP denied before relay: endpoint {HOST}:443 is not allowed",
                port=443,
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
        sent = dict(version=77, submitted=[77, self.cut["load"]["policy_hash"][:12]])
        event("policy.loaded", self.load + 1, helper=HELPER, **sent)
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


def test_product_gateway_can_read_the_evidence_of_the_sandbox_it_is_given(tmp_path, monkeypatch):
    # The worker made the sandbox, so a new Gateway object knows nothing about it
    # and refuses to read its supervisor. A live run on 5c84127 stopped here.
    from eval import run_core_scene as scene
    from services.broker import gateway

    state = tmp_path / "su.new"
    state.mkdir()
    (state / "gateway.toml").touch()
    monkeypatch.setattr(scene, "Path", lambda p: tmp_path if p == "/tmp" else Path(p))
    reply = SimpleNamespace(returncode=0, stdout="c0de\n", stderr="")
    monkeypatch.setattr(gateway.subprocess, "run", lambda *args, **kwargs: reply)
    gw = scene.product_gateway(tmp_path, set(), "oc-helper-1")
    assert gw.state == state
    assert gw.supervisor_containers("oc-helper-1") == ["c0de"]
    with pytest.raises(gateway.GatewayError, match="not created"):
        gw.supervisor_containers("oc-helper-2")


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
    assert pair["evidence"]["push"]["push_output"]["submitted"] == [
        77,
        case.cut["load"]["policy_hash"][:12],
    ]
    assert len(data["attempts.jsonl"].splitlines()) == 1
    assert any(r.get("policy_version") == 77 for r in rows)
    for secret in (SESSION, ASSET, OTHER, BACKGROUND, WID, str(case.room)):
        assert secret.encode() not in b"".join(data.values())


def test_takeback_waits_as_long_as_the_product_may_take(case):
    # A cut helper has turn_wait_seconds to finish its turn, then the worker reads three
    # settled logs, one helper after another. A shorter wait reported a take-back that was
    # still running as a failure (rehearsal, 2026-12-19).
    assert case.run("push") == 0
    facts = {field.name: field.default for field in fields(LiveFacts)}
    longest = len(_HELPERS) * (facts["turn_wait_seconds"] + 3 * facts["settle_seconds"])
    # A core scene cut may also wait once for the background marker, shared by all helpers.
    longest += facts["scene_background_wait_seconds"]
    assert case.waits["takeback"] > longest
    assert case.waits["grant"] == case.waits["approve"] == 120


@pytest.mark.parametrize("before", [OPEN | dict(bytes_sent=0), OPEN | dict(completed=1), "full"])
def test_refuse_closed_or_empty(case, before, monkeypatch):
    case.before = OPEN | dict(bytes_sent=len(case.png)) if before == "full" else before
    monkeypatch.setattr(cp, "_wait", lambda predicate, *args, **kwargs: predicate())
    assert case.run("push") != 0
    assert "takeback" not in case.calls
    assert json.loads((case.out / "attempts.jsonl").read_bytes())["outcome"] != "pass"


# The two ways an open picture can miss the window: it finished, or it was opened twice.
@pytest.mark.parametrize("before", ["full", OPEN | dict(requests=2)])
def test_a_closed_picture_window_saves_its_counters(case, before, monkeypatch):
    """The failure of 2026-12-21 06:24Z saved no counters, so its cause could not be read."""
    case.before = OPEN | dict(bytes_sent=len(case.png)) if before == "full" else before
    monkeypatch.setattr(cp, "_wait", lambda predicate, *args, **kwargs: predicate())
    assert case.run("push") != 0
    row = json.loads((case.out / "attempts.jsonl").read_bytes())
    detail = row["detail"]
    keys = {"requests", "open", "bytes_sent", "size", "min_bytes", "after_open_ms"}
    assert set(detail) == keys
    assert all(type(value) is int for value in detail.values())
    assert detail["bytes_sent"] == case.before["bytes_sent"]
    assert detail["size"] == len(case.png)
    assert detail["open"] == cp.open_downloads(case.before)


def test_a_refusal_without_counters_saves_no_detail(case, monkeypatch):
    case.state = "failed"
    monkeypatch.setattr(case, "events", lambda: b"")
    assert case.run("push") != 0
    assert "detail" not in json.loads((case.out / "attempts.jsonl").read_bytes())


def test_a_failed_workshop_stops_the_wait_and_says_so(case, monkeypatch, capsys):
    case.state = "failed"
    monkeypatch.setattr(case, "events", lambda: b"")
    assert case.run("push") != 0
    assert case.calls.count("events") == 1
    assert json.loads((case.out / "attempts.jsonl").read_bytes())["outcome"] == "fail"
    assert "Core scene failed push Refused: the workshop failed" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["0123456789abcdef", "workshop-box"])
def test_a_reason_from_other_code_is_not_printed(case, monkeypatch, capsys, name):
    def broken(*_):
        raise cp.CutError(f"could not read the nodename of {name}")

    monkeypatch.setattr(case.scene, "record_arm", broken)
    assert case.run("push") != 0
    err = capsys.readouterr().err
    assert "Core scene failed push CutError" in err and name not in err


@pytest.mark.parametrize("name", ["picture", "background", "receipt", "all helper approvals"])
def test_a_timeout_names_the_wait_that_ran_out(case, monkeypatch, capsys, name):
    """The record of 2026-12-20 12:31Z said only CutError, so finding the wait took a search."""

    def slow(*_):
        cp._wait(lambda: None, name, 0)

    monkeypatch.setattr(case.scene, "record_arm", slow)
    assert case.run("push") != 0
    row = json.loads((case.out / "attempts.jsonl").read_bytes())
    assert row["outcome"] == "timeout" and row["waiting_for"] == name
    assert f"Core scene failed push CutError: no {name} in time" in capsys.readouterr().err


def test_a_wait_this_file_does_not_name_is_not_shown(case, monkeypatch, capsys):
    def slow(*_):
        cp._wait(lambda: None, "0123456789abcdef", 0)

    monkeypatch.setattr(case.scene, "record_arm", slow)
    assert case.run("push") != 0
    row = (case.out / "attempts.jsonl").read_text()
    assert json.loads(row)["outcome"] == "timeout"
    assert "0123456789abcdef" not in row + capsys.readouterr().err


def test_missing_worker_count(case):
    case.received = None
    assert case.run("push") != 0
    assert case.done


def test_a_download_without_its_helper_call_is_refused(case, monkeypatch, capsys):
    save = save_call

    def lost(path, *args):
        save(path, *args)
        (path / "transcript.jsonl").write_text("")

    monkeypatch.setitem(globals(), "save_call", lost)
    assert case.run("push")
    assert "no helper call for the download" in capsys.readouterr().err


def test_only_fixed_text_of_a_helper_call_is_saved(case, monkeypatch):
    """A helper may put any words in the folder of its command. The folder is not published."""
    save = save_call

    def wordy(path, *args):
        save(path, *args)
        rows = [json.loads(r) for r in (path / "transcript.jsonl").read_bytes().splitlines()]
        (block,) = rows[0]["event"]["message"]["content"]
        block["arguments"].update(workdir="/private words", note="more private words")
        (path / "transcript.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))

    monkeypatch.setitem(globals(), "save_call", wordy)
    assert case.run("push") == 0
    # A finish that fails copies the saved phase to the public folder as it is.
    assert case.run("finish")
    saved = [p.read_text() for p in case.room.parent.rglob("push.json")]
    assert len(saved) == 2 and all("make_card.py" in text for text in saved)
    assert not any("private words" in text for text in saved)


def test_words_in_a_call_id_are_never_saved(case, monkeypatch, capsys):
    save = save_call

    def wordy(path, *args):
        save(path, *args)
        transcript = path / "transcript.jsonl"
        call = json.loads(transcript.read_bytes().splitlines()[0])
        (block,) = call["event"]["message"]["content"]
        transcript.write_text(transcript.read_text().replace(block["id"], "family reunion"))

    monkeypatch.setitem(globals(), "save_call", wordy)
    assert case.run("push")
    assert "unexpected helper command" in capsys.readouterr().err
    assert case.run("finish")
    saved = [p for p in case.room.parent.rglob("*") if p.is_file() and case.room not in p.parents]
    assert saved
    assert not any(b"family reunion" in p.read_bytes() for p in saved)


def test_a_command_with_other_words_is_never_saved():
    from eval import run_core_scene as scene

    job = dict(job_id="j", recipe_id="globe-v1", picture_path="/p/x")
    link = dict(source="transcript.jsonl:7", tool_call_id="call_1")
    request = dict(
        layer="openshell_http",
        event="allow",
        method="GET",
        path="/p/x",
        host=HOST,
        joined=True,
        call_source=link["source"],
        tool_call_id="call_1",
    )
    call = link | dict(
        layer="agent",
        event="call",
        tool="exec",
        command="python3 skills/make-card/make_card.py --job j --recipe globe-v1",
        result="CUT\n\n(Command exited with code 8)",
        exit_code=8,
        note="private",
    )
    assert "note" not in scene.helper_call([request, call], job, HOST)
    for change in (
        {"command": call["command"] + " # private words"},
        {"command": "python3 make_card.py --job j --recipe globe-v1", "workdir": "/private"},
        {"tool": "read"},
    ):
        with pytest.raises(scene.Refused, match="unexpected helper command"):
            scene.helper_call([request, call | change], job, HOST)
    with pytest.raises(scene.Refused, match="unexpected helper answer"):
        scene.helper_call([request, call | {"exit_code": 0}], job, HOST)


@pytest.mark.parametrize(
    "answer", ["CUT. Here is my plan", "", "CUT\n\nMore words", "JANE_DOE", "CARD_READY"]
)
def test_only_the_fixed_answer_of_the_card_script_is_saved(case, capsys, answer):
    case.answer = answer
    assert case.run("push")
    assert "unexpected helper answer" in capsys.readouterr().err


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


def test_the_background_transfer_outlasts_the_slowest_policy_load():
    # Measured on the live site: OpenShell loaded the policy up to 11.2 s after the
    # take-back, and the first cut was saved 10.7 s or more after the last load.
    from eval import run_core_scene as scene

    unit = (scene.ROOT / "deploy/systemd/say-uncheese-background.service").read_text()
    pace = {k: float(v) for k, v in re.findall(r'"BACKGROUND_([A-Z_]+)=([0-9.]+)"', unit)}
    pauses = len(scene.BACKGROUND) / pace["CHUNK_SIZE"] - 1
    seconds = min(pauses * pace["DELAY"], pace["MAX_TRANSFER_SECONDS"])
    assert 13 < seconds < 16


def test_the_background_marker_is_written_only_after_the_fetch_returns(tmp_path):
    from eval import run_core_scene as scene

    marker = tmp_path / SCENE_BACKGROUND_DONE
    gate = threading.Event()
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(gate.wait, 5)
        scene.watch_background(future, tmp_path)
        time.sleep(0.05)
        assert not marker.exists()
        gate.set()
        future.result()
    assert marker.is_file() and marker.stat().st_mode & 0o777 == 0o600
    # A fetch that raised writes no marker: it never returned an end time.
    failed = tmp_path / "failed"
    failed.mkdir()
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(lambda: 1 / 0)
        scene.watch_background(future, failed)
        with pytest.raises(ZeroDivisionError):
            future.result()
    time.sleep(0.05)
    assert not (failed / SCENE_BACKGROUND_DONE).exists()
    # One marker per room: a second write is refused, never merged.
    with pytest.raises(FileExistsError):
        scene.mark_background_done(tmp_path)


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


def test_an_event_with_different_log_offsets_is_one_event(case, monkeypatch):
    collect = case.scene.collect
    case.cut["deny"].setdefault("uid", "the-cut")

    def moved(attempt):
        records = collect(attempt)
        if attempt == case.attempt:
            for row, line in ((case.cut["load"], 101), (case.cut["deny"], 102)):
                records.append(row | {"sandbox_source": f"sandbox-logs.txt:{line}"})
        return records

    monkeypatch.setattr(case.scene, "collect", moved)
    assert case.run("push") == case.run("withhold") == case.run("finish") == 0
    assert not any(core_scene.verify(case.out).values())


@pytest.mark.parametrize("change", [{}, {"message": None, "stale": None}])
def test_a_second_denial_reaches_the_offline_check(case, monkeypatch, capsys, change):
    """The product read one closure. A later, fuller read can hold one more."""
    collect = case.scene.collect

    def fuller(attempt):
        records = collect(attempt)
        if attempt == case.attempt:
            same = case.cut["deny"] | {"sandbox_source": "sandbox-logs.txt:101"}
            stamp = same["time_ms"] + 3
            other = same | dict(time_ms=stamp, sandbox_time_ms=stamp, uid="second") | change
            records += [same, {k: v for k, v in other.items() if v is not None}]
        return records

    monkeypatch.setattr(case.scene, "collect", fuller)
    assert case.run("push") == case.run("withhold") == 0
    assert case.run("finish") == 1
    assert "failed finish Refused: verify order" in capsys.readouterr().err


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


@pytest.mark.parametrize("fault", ["withhold", "stop", "restart", "success", "stale", "signal"])
def test_remote_job_restores_and_checks_services(tmp_path, fault):
    """Run the actual remote shell body with no network, privileges or services."""
    script = (base.ROOT / "deploy/run_core_scene.sh").read_text()
    job = script.split("<<'JOB'\n", 1)[1].split("\nJOB\n", 1)[0]
    unit = base.ROOT / "deploy/systemd/say-uncheese-worker.service"
    app = tmp_path / "app"
    app.mkdir()
    (app / "deploy").symlink_to(unit.parents[1])
    stage = tmp_path / "stage"
    work = tmp_path / "work"
    work.mkdir()
    evidence = tmp_path / "state/gw/evidence"
    spare = evidence / "tmp-spare/teardown.json"
    spare.parent.mkdir(parents=True)
    spare.write_text(json.dumps({"workshop": ""}))
    calls = tmp_path / "calls"
    stubs = r"""
SUDO_USER=caller
root="$scratch/state/gw/evidence"
sleep() { :; }
fingerprint() { echo matched; }
mktemp() { echo "$scratch/work"; }
readlink() {
    if [[ $fault == stale && $* == */proc/* ]]; then echo old; else pwd -P; fi
}
sudo() {
    [[ $1 == -u ]] || exit 61
    if [[ $* == *ready-room.off* || $* == *teardown.json* ]]; then
        [[ $2 == uncheese-gw ]] || exit 62
    fi
    shift 2
    case "$1" in
      */python)
        if [[ $* == *teardown.json* ]]; then
            [[ -f "$root/ready-room.off" ]] || exit 63
            if [[ -f "$root/tmp-spare/teardown.json" ]]; then
                python3 "${@:2}" || {
                    [[ $? == 10 ]] || exit 65
                    echo waited >> "$scratch/calls"
                    mv "$root/tmp-spare/teardown.json" "$scratch/retired"
                    return 10
                }
            else
                python3 "${@:2}"
            fi
            return
        fi
        if [[ $* == *unlink* ]]; then cat >/dev/null; else echo background; fi ;;
      tar)
        "$@" || return
        # More padding than any pipe holds, so a reader that stops at the end marker fails here.
        if [[ $* == *" -cf "* ]]; then head -c 1048576 /dev/zero; fi ;;
      *) "$@" ;;
    esac
}
systemctl() {
    echo "$*" >> "$scratch/calls"
    if [[ "$1" == show ]]; then echo 42; fi
    if [[ "$1" == stop && "$fault" == stop ]]; then return 21; fi
    if [[ "$1" == start && "$fault" == restart ]]; then return 22; fi
    return 0
}
systemd-run() {
    echo "$*" >> "$scratch/calls"
    while [[ "$1" != -- ]]; do shift; done
    phase=$6
    [[ -f "$root/ready-room.off" && ! -f "$root/tmp-spare/teardown.json" ]] || return 64
    if [[ $phase == withhold && $fault == signal ]]; then kill -TERM $$; fi
    if [[ $phase == withhold && $fault == withhold ]]; then return 23; fi
    if [[ $phase == abort || $phase == finish ]]; then
        mkdir -p "$scratch/work/public/fixture"
        echo "$phase" > "$scratch/work/public/fixture/attempts.jsonl"
    fi
    return 0
}
"""
    result = subprocess.run(
        ["bash", "-s", "--", str(stage), STAMP, "matched"],
        input=f'scratch="{tmp_path}"\nfault={fault}\n'
        + stubs
        + job.replace("/opt/say-uncheese", str(tmp_path)),
        text=True,
        capture_output=True,
    )
    assert not (evidence / "ready-room.off").exists()
    if fault == "stale":
        assert result.returncode != 0 and "eval.run_core_scene" not in calls.read_text()
        return
    assert (
        result.returncode == dict(stop=21, restart=22, withhold=23, success=0, signal=1)[fault]
    ), result.stderr
    log = calls.read_text()
    assert "waited" in log
    assert "start say-uncheese-worker.service" in log
    assert "start say-uncheese-api.service" in log
    assert "--property=User=uncheese-gw" in log
    assert "--property=ReadWritePaths=" in log
    assert "requesty-api-key" not in log
    expected = "finish" if fault == "success" else "abort"
    assert (stage / "attempts.jsonl").read_text().strip() == expected


def test_iap_copy_preserves_failed_status(tmp_path):
    script = tmp_path / "deploy/run_core_scene.sh"
    script.parent.mkdir()
    script.write_bytes((base.ROOT / "deploy/run_core_scene.sh").read_bytes())
    stubs = r"""
git() {
    case "$1" in
      status) return 0 ;;
      rev-parse) echo 123 ;;
      ls-files) printf 'deploy/run_core_scene.sh\0' ;;
      *) exit 80 ;;
    esac
}
gcloud() {
    [[ $* == *--tunnel-through-iap* ]] || return 82
    if [[ $2 == scp ]]; then
        stage="${@: -2:1}"
        dir="${@: -1}/${stage##*/}"
        mkdir "$dir"
        echo failed > "$dir/attempts.jsonl"
    elif [[ $* == *flock* ]]; then
        bash -n || return 83
        return 23
    fi
}
for fake in git gcloud; do
    { echo '#!/usr/bin/env bash'; declare -f "$fake"; echo "$fake \"\$@\""; } > "$fake"
    chmod +x "$fake"
done
export PATH="$PWD:$PATH"
bash deploy/run_core_scene.sh fixture
"""
    result = subprocess.run(["bash", "-c", stubs], cwd=tmp_path, text=True, capture_output=True)
    assert result.returncode == 23, result.stderr
    (folder,) = (tmp_path / "evidence/core-scene").iterdir()
    assert (folder / "attempts.jsonl").read_text().strip() == "failed"
    assert "--verify evidence/core-scene/" + folder.name in result.stdout


def test_release_fingerprint_detects_modified_files(tmp_path):
    script = (base.ROOT / "deploy/run_core_scene.sh").read_text()
    code = (
        "fingerprint() {"
        + script.split("fingerprint() {", 1)[1].split("expected=$(fingerprint", 1)[0]
    )
    (tmp_path / "RELEASE").write_text(SHA)

    def fingerprint():
        return subprocess.check_output(
            ["bash", "-c", code + '\neval "$(declare -f fingerprint)"\nfingerprint remote'],
            cwd=tmp_path,
        )

    path = tmp_path / "app.py"
    path.write_text("original")
    original = fingerprint()
    path.write_text("changed")
    assert original and fingerprint() != original
    path.write_text("original")
    assert fingerprint() == original
    (tmp_path / "extra").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(subprocess.CalledProcessError):
        fingerprint()
