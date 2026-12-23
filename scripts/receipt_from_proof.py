"""Print the status and ledger counts for one kept workshop.

Use the worker's Python 3.12 and the checkout at /opt/say-uncheese/app.
Set PROOF to one folder under /opt/say-uncheese/state/gw/evidence.
It must contain ledger.db and takeback/events.jsonl.
Set HELPER to the path of this script on the worker. Run these commands there.

    cd /opt/say-uncheese/app &&
    sudo -u uncheese-gw /opt/say-uncheese/venv/bin/python -I -B - "$PROOF" < "$HELPER"

Reading the script from stdin keeps it outside the frozen checkout.
CANNOT VERIFY the active worker release or the folder for a specific visit.
From a local checkout, run .venv/bin/python -I -B scripts/receipt_from_proof.py "$PROOF".
"""

import argparse
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

COUNTS = ("N", "K", "F", "pending", "unverified", "S", "U", "D")


def last_receipt(raw):
    """Select the last broker receipt in file order, including retries."""
    last = None
    for number, line in enumerate(raw.splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError as error:
            raise ValueError(f"Invalid JSON on event line {number}") from error
        if not isinstance(row, dict):
            raise ValueError(f"Expected an object on event line {number}")
        if row.get("event") != "receipt.ready":
            continue
        workshop = row.get("workshop")
        if not isinstance(workshop, str) or not workshop.strip():
            raise ValueError(f"Missing workshop on receipt.ready line {number}")
        if last is not None and workshop != last["workshop"]:
            raise ValueError("More than one workshop in receipt.ready events")
        last = row
    if last is None:
        raise ValueError("No receipt.ready event")
    if not isinstance(last.get("status"), str) or not last["status"].strip():
        raise ValueError("Missing receipt.ready status")
    return last


def receipt_from_proof(folder):
    from services.ledger.receipt import read

    event = last_receipt((folder / "takeback/events.jsonl").read_bytes())
    asset, revision = event.get("asset"), event.get("revision")
    if not isinstance(asset, str) or type(revision) is not int:
        raise ValueError("Expected a withdrawal asset and integer revision")

    # Match Ledger.accounting without opening a writable Ledger or running migrations.
    uri = (folder / "ledger.db").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db, db:
        db.execute("BEGIN")
        withdrawal = db.execute(
            "SELECT seq FROM events WHERE asset=? AND revision=? AND kind='withdraw'",
            (asset, revision),
        ).fetchone()
        if withdrawal is None:
            raise ValueError("No ledger withdrawal matches the receipt asset and revision")
        counts = read(db, asset, revision, withdrawal[0])
    return {"status": event["status"], **{key: counts[key] for key in COUNTS}}


def main(argv):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("proof", type=Path)
    args = parser.parse_args(argv)
    try:
        print(json.dumps(receipt_from_proof(args.proof)))
    except (OSError, ValueError, OverflowError, RuntimeError, sqlite3.Error) as error:
        print(f"FAIL {args.proof}: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    root = Path.cwd() if __file__ == "<stdin>" else Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    sys.exit(main(sys.argv[1:]))
