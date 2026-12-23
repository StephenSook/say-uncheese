"""A phone app counts as run only with a record of one whole loop on a device.

The record (evidence/device/<platform>.json) names the exact build that ran, the device and
the receipt the server kept for that visit. The iPhone record must come from a physical
phone. The receipt counts must add up the way services/ledger/receipt.py adds them.

usage:
    python3 -I scripts/check_device_run.py evidence/device/ios.json
"""

import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_IDS = {"ios": "app.sayuncheese.ios", "android": "app.sayuncheese.android"}
DONE = {"complete", "already_taken_back"}
COUNTS = ("N", "K", "F", "pending", "unverified", "S", "U", "D")
TEXT = ("version", "build", "device", "os", "distribution", "ran_at", "workshop_id", "source")
STAMP = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")


def live_origin(root: Path) -> str:
    return tomllib.loads((root / "deploy/front.toml").read_text())["api_origin"]


def problems(record: dict, root: Path = ROOT) -> list[str]:
    platform = record.get("platform")
    if platform not in APP_IDS:
        return [f"platform must be one of {sorted(APP_IDS)}"]
    out = []
    if record.get("app_id") != APP_IDS[platform]:
        out.append(f"app_id must be {APP_IDS[platform]}")
    for key in TEXT:
        if not isinstance(record.get(key), str) or not record[key].strip():
            out.append(f"{key} is missing")
    if isinstance(record.get("ran_at"), str) and not STAMP.match(record["ran_at"]):
        out.append("ran_at must be UTC in the form YYYY-MM-DDTHH:MM:SSZ")
    if record.get("api_origin") != live_origin(root):
        out.append("api_origin must be the live API in deploy/front.toml")
    if record.get("physical") is not True and platform == "ios":
        out.append("the iPhone run must be on a physical phone")
    receipt = record.get("receipt")
    if not isinstance(receipt, dict):
        return out + ["receipt is missing"]
    if receipt.get("status") not in DONE:
        out.append(f"receipt status must be one of {sorted(DONE)}")
    counts = {key: receipt.get(key) for key in COUNTS}
    bad = [key for key, value in counts.items() if type(value) is not int or value < 0]
    if bad:
        return out + [f"receipt counts must be whole numbers: {', '.join(bad)}"]
    if counts["N"] < 1:
        out.append("receipt N is 0: a loop with no affected card proves nothing")
    if counts["N"] != counts["K"] + counts["F"] + counts["pending"] + counts["unverified"]:
        out.append("receipt counts do not add up: N must equal K + F + pending + unverified")
    return out


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(__doc__.strip().splitlines()[-1].strip())
        return 2
    path = Path(argv[0])
    found = problems(json.loads(path.read_text()))
    for line in found:
        print(f"FAIL {path}: {line}")
    if found:
        return 1
    print(f"OK {path}: one whole loop recorded")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
