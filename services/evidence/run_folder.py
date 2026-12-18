"""Save one withdrawal and the scenario's attempt history in a new folder."""

import json
from hashlib import sha256
from pathlib import Path

from .receipts import build_chain


def _line(value):
    return (json.dumps(value, ensure_ascii=False, allow_nan=False) + "\n").encode()


def write_run(
    folder,
    *,
    build,
    scenario,
    started_at,
    finished_at,
    complete,
    records,
    receipt,
    controls,
    attempts,
    inputs,
):
    """Use the folder name as the run ID. Pass input hashes saved at run time."""
    folder = Path(folder)
    chain = build_chain(records)
    if not chain:
        raise ValueError("Cannot save an empty chain")
    data = {
        "records.json": _line(chain),
        "HEAD": (chain[-1]["hash"] + "\n").encode(),
        "receipt.json": _line(receipt),
        "controls.json": _line(controls),
        "attempts.jsonl": b"".join(_line(attempt) for attempt in attempts),
    }
    manifest = dict(
        schema="say-uncheese/run/v1",
        run_id=folder.name,
        build=build,
        scenario=scenario,
        started_at=started_at,
        finished_at=finished_at,
        complete=complete,
        inputs=inputs,
        files={name: sha256(body).hexdigest() for name, body in data.items()},
    )
    # Encode everything first. A partial write leaves no manifest to verify.
    data["run.json"] = _line(manifest)
    folder.mkdir(parents=True, exist_ok=False)
    for name, body in data.items():
        with (folder / name).open("xb") as out:
            out.write(body)
