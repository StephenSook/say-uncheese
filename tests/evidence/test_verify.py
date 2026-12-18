"""Build evidence from saved collector inputs and a real withdrawal."""

import json
import re
import shutil
import subprocess
import sys
from contextlib import closing
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

import pytest

from services.evidence.collector import collect
from services.evidence.receipts import build_chain, verify
from services.evidence.run_folder import write_run
from services.ledger import Ledger
from tests.ledger.helpers import A, draw, ready, verify_draw

ROOT = Path(__file__).resolve().parents[2]
INPUTS = [
    "services/renderer_py/render.py",
    "services/ledger/ledger.py",
    "services/ledger/receipt.py",
    "services/guard/guard.py",
]


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def run(tmp_path):
    start = datetime.now(UTC).isoformat()
    folder = shutil.copytree(Path(__file__).with_name("fixtures"), tmp_path / "attempt")
    gateway = folder / "gateway"
    (gateway / "gateway.log.txt").rename(gateway / "gateway.log")
    records = collect(folder, gateway)
    with closing(Ledger(tmp_path / "work.sqlite", verify_release=verify_draw)) as ledger:
        ledger.pin_recipe("family", A, '{"template":"clean"}')
        ledger.grant(A)
        sent = ready(ledger)
        ledger.send(sent, ledger.authorize(sent, ledger.revision))
        ready(ledger)
        ready(ledger)
        ready(ledger, inputs=[])
        withdrawal = ledger.take_back(A)
        rebuilt, failed = withdrawal.replacements
        ledger.mark_failed(failed)
        ledger.render(rebuilt, draw)
        ledger.collect(rebuilt)
        ledger.send(rebuilt, ledger.authorize(rebuilt, ledger.revision))
        receipt = ledger.accounting(A, withdrawal.revision)
        query = "SELECT seq,kind,version,revision FROM events ORDER BY seq"
        for seq, event, version, revision in ledger.db.execute(query):
            records.append(
                dict(
                    layer="ledger",
                    event=event,
                    source=f"events:{seq}",
                    time_ms=None,
                    operation_id=seq,
                    version=version,
                    revision=revision,
                )
            )
    return dict(
        build="a" * 40,
        scenario="withdraw",
        started_at=start,
        finished_at=datetime.now(UTC).isoformat(),
        complete=True,
        records=records,
        receipt=receipt,
        controls=[
            dict(name=name, expected=True, observed=True, passed=True)
            for name in ("old-permission", "delivery-verifier")
        ],
        attempts=[
            dict(run_id=name, scenario="withdraw", started_at=start, outcome=result)
            for name, result in [("first", "timeout"), ("second", "fail"), ("run", "pass")]
        ],
        inputs={name: digest(ROOT / name) for name in INPUTS},
    )


def test_write_once(tmp_path, run):
    folder = tmp_path / "runs/run"
    write_run(folder, **run)
    files = {"records.json", "HEAD", "receipt.json", "controls.json", "attempts.jsonl"}
    assert {p.name for p in folder.iterdir()} == files | {"run.json"}
    manifest = json.loads((folder / "run.json").read_bytes())
    assert manifest == {
        "schema": "say-uncheese/run/v1",
        "run_id": folder.name,
        "files": {name: digest(folder / name) for name in files},
        **{
            k: run[k]
            for k in ("build", "scenario", "started_at", "finished_at", "complete", "inputs")
        },
    }
    chain = json.loads((folder / "records.json").read_bytes())
    assert chain == build_chain(run["records"])
    assert (folder / "HEAD").read_bytes() == (chain[-1]["hash"] + "\n").encode()
    assert verify(chain, chain[-1]["hash"]) is None
    for key in ("receipt", "controls"):
        assert json.loads((folder / f"{key}.json").read_bytes()) == run[key]
    lines = (folder / "attempts.jsonl").read_bytes().splitlines()
    assert [json.loads(line) for line in lines] == run["attempts"]
    before = {p.name: p.read_bytes() for p in folder.iterdir()}
    with pytest.raises(FileExistsError):
        write_run(folder, **(run | {"scenario": "another"}))
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == before


def test_no_folder_for_empty_chain(tmp_path, run):
    with pytest.raises(ValueError, match="empty"):
        write_run(tmp_path / "run", **(run | {"records": []}))
    assert not (tmp_path / "run").exists()


SCRIPT = ROOT / "verify_evidence.py"


def cli(*args, script=SCRIPT):
    result = subprocess.run(
        [sys.executable, "-I", script, *args], capture_output=True, text=True, check=False
    )
    assert not result.stderr
    return result.returncode, result.stdout.splitlines()


def test_verify_written_run_and_build(tmp_path, run):
    folder = tmp_path / "run"
    write_run(folder, **run)
    assert cli("--build", run["build"], folder) == (0, ["PASS run", "1 passed, 0 failed"])
    assert cli(folder, "--build", "b" * 40) == (1, ["FAIL run: stale", "0 passed, 1 failed"])


def test_discovery(tmp_path, run):
    script = tmp_path / SCRIPT.name
    shutil.copyfile(SCRIPT, script)
    runs = tmp_path / "evidence/runs"
    runs.mkdir(parents=True)
    assert cli(script=script) == (1, ["FAIL evidence/runs: missing", "0 passed, 0 failed"])
    for name in INPUTS:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, path)
    write_run(runs / "run", **run)
    assert cli(script=script) == (0, ["PASS run", "1 passed, 0 failed"])
    (runs / "bad").mkdir()
    assert cli(script=script) == (1, ["FAIL bad: hash", "PASS run", "1 passed, 1 failed"])
    (tmp_path / INPUTS[0]).write_bytes(b"changed")
    assert cli(runs / "run", script=script)[1][0] == "FAIL run: stale"


@pytest.mark.parametrize(
    ("reason", "plant"),
    [
        ("missing", lambda r: drop(r, "LOADED")),
        ("missing", lambda r: event(r, "LOADED").update(unjoined_reason="wrong helper")),
        ("missing", lambda r: drop_queue(r, r["receipt"]["rows"][0]["old_version_id"])),
        ("missing", lambda r: drop_queue(r, r["receipt"]["U_rows"][0]["version_id"])),
        ("missing", lambda r: drop(r, "withdraw")),
        ("missing", lambda r: drop(r, "queue")),
        ("missing", lambda r: drop(r, "supersede")),
        ("missing", lambda r: drop(r, "send")),
        ("missing", lambda r: drop(r, "send", last=True)),
        ("missing", lambda r: drop(r, "queue", last=True)),
        ("missing", lambda r: r["receipt"]["rows"][0].update(withdrawal_revision=99)),
        ("missing", lambda r: r["receipt"]["rows"][0].update(sent_revision=99)),
        ("duplicate", lambda r: repeat(r, "request")),
        ("duplicate", lambda r: repeat(r, "withdraw")),
        ("duplicate", lambda r: repeat(r, "send")),
        (
            "duplicate",
            lambda r: r["receipt"]["rows"][1].update(
                replacement_version_id=r["receipt"]["rows"][0]["replacement_version_id"]
            ),
        ),
        ("unexplained", lambda r: event(r, "card").update(version=999)),
        ("unexplained", lambda r: event(r, "ledger").update(ledger_version=999)),
        ("unexplained", lambda r: event(r, "render").update(version=999)),
        ("stale", lambda r: r["inputs"].clear()),
        ("stale", lambda r: r["inputs"].pop(INPUTS[-1])),
        ("stale", lambda r: r["inputs"].update({"../outside": "0" * 64})),
        ("control", lambda r: r["controls"].pop()),
        ("control", lambda r: r["controls"].pop(0)),
        ("control", lambda r: r["controls"][0].update(passed=1)),
        ("control", lambda r: r["controls"][1].update(observed=False)),
        ("count", lambda r: r["receipt"].update(N=99)),
        ("count", lambda r: r["receipt"].update(D=1)),
        ("count", lambda r: r["receipt"].pop("D")),
        ("count", lambda r: r["receipt"].update(F=0, failed=0, K=r["receipt"]["N"])),
        ("count", lambda r: r["receipt"].update(F=True)),
        ("count", lambda r: r["receipt"]["rows"][0].update(release_check=False)),
        ("count", lambda r: r["receipt"].update(U=0)),
        (
            "count",
            lambda r: r["records"].append(
                dict(
                    layer="ledger",
                    event="send",
                    source="late",
                    time_ms=None,
                    version=r["receipt"]["rows"][0]["old_version_id"],
                    revision=r["receipt"]["rows"][0]["withdrawal_revision"],
                )
            ),
        ),
        ("attempts", lambda r: r["attempts"].pop()),
        ("attempts", lambda r: r["attempts"][0].update(outcome="ignored")),
    ],
)
def test_plants(tmp_path, run, reason, plant):
    # Make the change before writing so the hashes are right for the changed data.
    plant(run)
    folder = tmp_path / "run"
    write_run(folder, **run)
    assert cli(folder) == (1, [f"FAIL run: {reason}", "0 passed, 1 failed"])


def event(run, name, last=False):
    matches = [r for r in run["records"] if r["event"] == name]
    return matches[-1 if last else 0]


def drop(run, name, last=False):
    run["records"].remove(event(run, name, last))


def drop_queue(run, version):
    run["records"].remove(
        next(r for r in run["records"] if r["event"] == "queue" and r["version"] == version)
    )


def repeat(run, name):
    run["records"].append(event(run, name) | {"source": "another"})


@pytest.mark.parametrize("status", ["pending", "unverified"])
def test_only_incomplete_can_have_unfinished_work(tmp_path, run, status):
    receipt = run["receipt"]
    receipt["K"] -= 1
    receipt[status] += 1
    row = receipt["rows"][0]
    row["status"] = status
    if status == "pending":
        drop(run, "send", last=True)
        row.update(sent_revision=None, release_check=None)
    for complete in (False, True):
        folder = tmp_path / str(complete) / "run"
        write_run(folder, **(run | {"complete": complete}))
        assert cli(folder)[1][0] == ("FAIL run: count" if complete else "PASS run")


@pytest.mark.parametrize("plant", ["changed", "extra", "head", "prefix", "jsonl", "link"])
def test_file_plants(tmp_path, run, plant):
    folder = tmp_path / "run"
    write_run(folder, **run)
    path = folder / "run.json"
    manifest = json.loads(path.read_bytes())
    if plant == "changed":
        (folder / "receipt.json").write_bytes(b"{}")
    elif plant == "extra":
        (folder / "extra").touch()
    elif plant == "link":
        outside = (folder / "receipt.json").rename(tmp_path / "outside")
        (folder / "receipt.json").symlink_to(outside)
    else:
        name = {"prefix": "records.json", "head": "HEAD", "jsonl": "attempts.jsonl"}[plant]
        target = folder / name
        if plant == "prefix":
            target.write_text(json.dumps(json.loads(target.read_bytes())[:-1]))
        elif plant == "head":
            target.write_bytes(target.read_bytes().rstrip())
        else:
            target.write_bytes(b"bad json\n" + target.read_bytes())
        manifest["files"][name] = digest(target)
        path.write_text(json.dumps(manifest))
    reason = "attempts" if plant == "jsonl" else "hash"
    assert cli(folder) == (1, [f"FAIL run: {reason}", "0 passed, 1 failed"])


def test_service_and_standalone_agree(run):
    from verify_evidence import verify_chain

    chain = build_chain([*run["records"], {"text": "caf\u00e9"}])
    head = chain[-1]["hash"]
    for candidate in (chain, chain[:-1], chain[::-1], [*chain, chain[0]]):
        assert verify_chain(candidate, head) == verify(candidate, head)
    for field, value in [("record", {"edited": True}), ("hash", "0" * 64), ("previous", "")]:
        changed = [chain[0] | {field: value}, *chain[1:]]
        assert verify_chain(changed, head) == verify(changed, head)


def test_selftest():
    code, lines = cli("--selftest")
    assert code == 0 and len(lines) == 1
    match = re.fullmatch(r"selftest: (\d+) of (\d+) passed", lines[0])
    assert match and int(match[1]) == int(match[2]) >= 11


def check_run(tmp_path, run, reason=None):
    folder = tmp_path / "run"
    write_run(folder, **run)
    if reason is None:
        assert cli(folder) == (0, ["PASS run", "1 passed, 0 failed"])
    else:
        assert cli(folder) == (1, [f"FAIL run: {reason}", "0 passed, 1 failed"])


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize("value", [False, None, 1])
def test_positive_control(tmp_path, run, index, value):
    run["controls"][index].update(expected=value, observed=value)
    check_run(tmp_path, run, "control")


@pytest.mark.parametrize("count", [0, 1, 2])
def test_late_count(tmp_path, run, count):
    run["complete"] = False
    run["receipt"]["D"] = count
    row = run["receipt"]["rows"][0]
    run["records"].append(
        dict(
            layer="ledger",
            event="send",
            source="late",
            time_ms=None,
            version=row["old_version_id"],
            revision=row["withdrawal_revision"],
        )
    )
    check_run(tmp_path, run, None if count == 1 else "count")


def test_inflated_late_count(tmp_path, run):
    run["complete"] = False
    run["receipt"]["D"] = 1
    check_run(tmp_path, run, "count")


@pytest.mark.parametrize("plant", ["changed", "unknown", "missing", "invalid", "absent", "wrong"])
def test_snapshot_proof(tmp_path, run, plant):
    receipt = run["receipt"]
    row = receipt["U_rows"][0]
    if plant == "changed":
        row["current_digest"] = "b" * 64
    elif plant == "unknown":
        row["snapshot_digest"] = None
    elif plant == "missing":
        del row["current_digest"]
    elif plant == "invalid":
        row.update(snapshot_digest="bad", current_digest="bad")
    elif plant == "absent":
        del receipt["U_candidates"]
    else:
        receipt["U_candidates"] = []
    check_run(tmp_path, run, "count")


@pytest.mark.parametrize(
    "before,current,status", [(None, "a" * 64, "unknown"), ("a" * 64, None, "changed")]
)
def test_nullable_snapshot(tmp_path, run, before, current, status):
    receipt = run["receipt"]
    receipt["U_rows"][0].update(snapshot_digest=before, current_digest=current, status=status)
    receipt.update(U=0, U_candidates=[])
    receipt["U_" + status] = 1
    check_run(tmp_path, run)


@pytest.mark.parametrize("later,sent", [(False, False), (False, True), (True, True)])
def test_extra_supersede(tmp_path, run, later, sent):
    send = event(run, "send", last=True)
    row = run["receipt"]["rows"][0 if sent else 1]
    revision = row["withdrawal_revision"] + int(later)
    send["revision"] = run["receipt"]["rows"][0]["sent_revision"] = revision
    run["records"].insert(
        run["records"].index(send),
        dict(
            layer="ledger",
            event="supersede",
            source="extra",
            time_ms=None,
            version=row["replacement_version_id"],
            revision=revision,
        ),
    )
    check_run(tmp_path, run, "missing")


@pytest.mark.parametrize(
    "sent,check,status,valid",
    [
        (False, False, "failed", False),
        (False, False, "pending", False),
        (False, True, "passed", False),
        (False, None, "failed", True),
        (False, None, "pending", True),
        (True, False, "pending", False),
        (True, None, "failed", False),
        (True, None, "pending", True),
        (True, False, "failed", True),
        (True, True, "passed", True),
        (True, True, "unverified", True),
        (True, 1, "passed", False),
    ],
)
def test_release_state(tmp_path, run, sent, check, status, valid):
    run["complete"] = False
    receipt = run["receipt"]
    row = receipt["rows"][0]
    if not sent:
        drop(run, "send", last=True)
        row["sent_revision"] = None
    row.update(status=status, release_check=check)
    receipt["K"] -= 1
    receipt[{"passed": "K", "failed": "F"}.get(status, status)] += 1
    receipt["failed"] = receipt["F"]
    check_run(tmp_path, run, None if valid else "count")


@pytest.mark.parametrize("repeat_event", [None, "authorize", "send"])
def test_reauthorization(tmp_path, run, repeat_event):
    send = event(run, "send", last=True)
    auth = event(run, "authorize", last=True)
    revision = auth["revision"] + 1
    grant = dict(layer="ledger", event="grant", revision=revision, time_ms=None, source="grant")
    fresh = dict(
        layer="ledger",
        event="authorize",
        version=auth["version"],
        revision=revision,
        time_ms=None,
        source="fresh",
    )
    run["records"].insert(run["records"].index(send), grant)
    run["records"].insert(run["records"].index(send), fresh)
    send["revision"] = run["receipt"]["rows"][0]["sent_revision"] = revision
    if repeat_event:
        again = fresh | {"event": repeat_event}
        if repeat_event == "send":
            again["revision"] += 1
        run["records"].append(again)
    check_run(tmp_path, run, "duplicate" if repeat_event else None)


@pytest.mark.parametrize("plant", ["different", "equivalent", "earlier", "invalid"])
def test_run_times(tmp_path, run, plant):
    start = datetime.fromisoformat(run["started_at"])
    earlier = (start - timedelta(seconds=1)).isoformat()
    if plant == "different":
        run["attempts"][-1]["started_at"] = earlier
    elif plant == "equivalent":
        run["attempts"][-1]["started_at"] = start.isoformat().replace("+00:00", "Z")
    else:
        run["finished_at"] = earlier if plant == "earlier" else "bad"
    check_run(tmp_path, run, {"different": "attempts", "equivalent": None}.get(plant, "hash"))


@pytest.mark.parametrize(
    "args",
    [
        ["--build", "bad"],
        ["--build", "g" * 40],
        ["--build", "a" * 40, "--build", "a" * 40],
        ["--build", "bad", "--build", "a" * 40],
        ["--selftest", "--build", "a" * 40],
        ["--selftest", "run"],
        ["--selftest", "--selftest"],
        ["--help", "--selftest"],
    ],
)
def test_usage(args):
    result = subprocess.run([sys.executable, "-I", SCRIPT, *args], capture_output=True)
    assert result.returncode == 2
    assert b"usage:" in result.stderr and not result.stdout


@pytest.mark.parametrize("name", ["bad\nPASS forged", "bad\\id", "bad\u2028id", "bad\x85id"])
def test_folder_name(tmp_path, run, name):
    run["attempts"][-1]["run_id"] = name
    write_run(tmp_path / name, **run)
    code, lines = cli(tmp_path / name)
    assert code == 1
    assert len(lines) == 2 and lines[0].startswith("FAIL ") and lines[0].endswith(": hash")
    assert lines[1] == "0 passed, 1 failed"


@pytest.mark.parametrize("name", ["../old", "a\\b", "old\rPASS", ".", ".."])
def test_attempt_name(tmp_path, run, name):
    run["attempts"][0]["run_id"] = name
    check_run(tmp_path, run, "attempts")


@pytest.mark.parametrize("error", [PermissionError, LookupError])
def test_discovery_errors(tmp_path, run, monkeypatch, capsys, error):
    import verify_evidence as verifier

    for name in INPUTS:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, path)
    parent = tmp_path / "evidence/runs"
    write_run(parent / "run", **run)
    (parent / "dangling").symlink_to(parent / "absent")
    (parent / "link").symlink_to(parent / "run")
    (parent / "denied").mkdir()
    (parent / "plain").touch()
    original = Path.lstat

    def inspect(path, *args, **kwargs):
        if path == parent / "denied":
            raise error
        return original(path, *args, **kwargs)

    monkeypatch.setattr(verifier, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", [str(SCRIPT)])
    monkeypatch.setattr(Path, "lstat", inspect)
    assert verifier.main() == 1
    assert capsys.readouterr().out.splitlines() == [
        "FAIL dangling: hash",
        "FAIL denied: hash",
        "FAIL link: hash",
        "FAIL plain: hash",
        "PASS run",
        "1 passed, 4 failed",
    ]


@pytest.mark.parametrize("result", [None, "hash", "ignore-id"])
def test_selftest_detects_regression(monkeypatch, result):
    import verify_evidence as verifier

    if result == "ignore-id":
        monkeypatch.setattr(verifier, "valid_id", lambda name: True)
    else:
        monkeypatch.setattr(verifier, "verify_folder", lambda *args, **kwargs: result)
    assert verifier.selftest() == 1


def test_head_failure_cleans_sibling(tmp_path, run, monkeypatch):
    folder = tmp_path / "runs/run"
    original = Path.open

    def fail_head(path, *args, **kwargs):
        if path.name == "HEAD":
            assert (path.parent / "records.json").is_file()
            raise OSError("HEAD write failed")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fail_head)
    with pytest.raises(OSError, match="HEAD write failed"):
        write_run(folder, **run)
    assert not folder.exists()
    assert list(folder.parent.iterdir()) == []


def test_publish_refuses_racing_directory(tmp_path, run, monkeypatch):
    folder = tmp_path / "runs/run"
    original = Path.open

    def race(path, *args, **kwargs):
        if path.name == "HEAD":
            folder.mkdir(exist_ok=True)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", race)
    with pytest.raises(FileExistsError):
        write_run(folder, **run)
    assert list(folder.iterdir()) == []
    assert list(folder.parent.iterdir()) == [folder]


@pytest.mark.parametrize(
    "field,value",
    [
        ("extra", "unexpected"),
        ("schema", "other"),
        ("run_id", "other"),
        ("scenario", "  "),
        ("scenario", "changed"),
        ("scenario", 1),
        ("complete", 1),
        ("started_at", None),
        ("finished_at", "invalid"),
        ("finished_at", "9999-01-01T00Z"),
        ("inputs", []),
        ("files", []),
        ("build", "0" * 39),
        ("build", False),
    ],
)
def test_strict_manifest(tmp_path, run, field, value):
    folder = tmp_path / "run"
    write_run(folder, **run)
    path = folder / "run.json"
    manifest = json.loads(path.read_bytes())
    manifest[field] = value
    path.write_text(json.dumps(manifest))
    reason = {
        "scenario": "attempts" if value == "changed" else "hash",
        "inputs": "stale",
        "build": "stale",
    }.get(field, "hash")
    assert cli(folder) == (1, [f"FAIL run: {reason}", "0 passed, 1 failed"])


@pytest.mark.parametrize("index", [0, -1])
@pytest.mark.parametrize("missing", [True, False])
def test_attempt_scenario(tmp_path, run, index, missing):
    if missing:
        del run["attempts"][index]["scenario"]
    else:
        run["attempts"][index]["scenario"] = "another"
    check_run(tmp_path, run, "attempts")


def test_receipt_code_required(tmp_path, run):
    del run["inputs"]["services/ledger/receipt.py"]
    check_run(tmp_path, run, "stale")


def test_documented_inputs():
    import verify_evidence as verifier

    document = (ROOT / "docs/EVIDENCE.md").read_text()
    assert set(INPUTS) == verifier.INPUTS
    for name in INPUTS:
        assert f"`{name}`" in document
