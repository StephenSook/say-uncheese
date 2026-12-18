"""Build evidence from saved collector inputs and a real withdrawal."""

import json
import shutil
from contextlib import closing
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

import pytest

from services.evidence.collector import collect
from services.evidence.receipts import build_chain, verify
from services.evidence.run_folder import write_run
from services.ledger import Ledger
from tests.ledger.helpers import A, draw, ready, verify_draw

ROOT = Path(__file__).resolve().parents[2]
INPUTS = ["services/renderer_py/render.py", "services/ledger/ledger.py", "services/guard/guard.py"]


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
            dict(run_id=name, started_at=start, outcome=result)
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
