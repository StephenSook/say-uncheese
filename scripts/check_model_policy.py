"""Fail unless every hosted model runs on a host that keeps no data and does not train on it.

The facts come from Requesty's public model list, which needs no key. A model passes
only when its row says, as plain booleans, that the host keeps no data, does not
train on it and supports tool calls, and when it is not due to retire before the
public watch ends. NVIDIA's own API (`nvidia/` IDs, any case) always fails: it runs under trial
terms that forbid production use. An error, a missing row or a short list is never
a pass.
"""

import argparse
import json
import sys
from datetime import UTC, datetime
from http.client import HTTPException
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services.workshop.hosted_models import HOSTED_FALLBACKS, HOSTED_MODEL  # noqa: E402

MODELS = "https://router.requesty.ai/v1/models"
# The list had 839 rows on 2026-12-22. A cut or cached sample is not proof.
FLOOR = 200
# Noon US Eastern on Jan 8 2027, when the watch in docs/MONITORS.md retires.
WATCH_END = datetime(2027, 1, 8, 17, tzinfo=UTC)


def unique(pairs):
    # json.loads keeps the last of two equal keys, so one row could say both.
    keys = [key for key, _ in pairs]
    if len(set(keys)) != len(keys):
        raise ValueError("repeated key in the model list")
    return dict(pairs)


def parse(body):
    return json.loads(body, object_pairs_hook=unique)


def read_models(url=MODELS, timeout=30):
    request = Request(url, headers={"User-Agent": "say-uncheese-model-policy"})
    with build_opener(ProxyHandler({})).open(request, timeout=timeout) as response:
        return parse(response.read())


def retirement(value):
    """Return the retirement time from whole seconds, as an int or a digit string."""
    if type(value) is str and value.isascii() and value.isdigit():
        value = int(value)
    if type(value) is not int:
        raise ValueError("not whole seconds")
    return datetime.fromtimestamp(value, UTC)


def problem(row):
    """Return what is wrong with one model row, or None."""
    if row["id"].lower().startswith("nvidia/"):
        return "NVIDIA trial terms forbid production use"
    if row.get("data_retention") is not False:
        return "keeps data"
    if row.get("data_used_for_training") is not False:
        return "trains on data"
    if row.get("supports_tool_calling") is not True:
        return "no tool calls"
    # The list gives null when no retirement is planned.
    retires = row.get("retires")
    if retires is not None:
        try:
            when = retirement(retires)
        except (ValueError, OverflowError, OSError):
            return "unreadable retirement date"
        if when < WATCH_END:
            return f"retires {when:%Y-%m-%d}, before the watch ends"
    return None


def verdict(data, models):
    """Return (ok, lines) for the given model IDs."""
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        return False, ["FAIL unreadable model list"]
    named = sum(1 for row in rows if isinstance(row.get("id"), str) and row["id"])
    if named < FLOOR:
        return False, [f"FAIL model list has {named} rows, expected at least {FLOOR}"]
    if not models:
        return False, ["FAIL no models to check"]
    lines = []
    for model in models:
        found = [row for row in rows if row.get("id") == model]
        if not found:
            lines.append(f"FAIL {model}: not in the model list")
        elif len(found) > 1:
            lines.append(f"FAIL {model}: listed {len(found)} times")
        elif reason := problem(found[0]):
            lines.append(f"FAIL {model}: {reason}")
        else:
            lines.append(f"PASS {model}: keeps no data, does not train on it")
    return all(line.startswith("PASS ") for line in lines), lines


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--model", action="append", help="check this ID instead of the product defaults"
    )
    args = parser.parse_args(argv)
    models = tuple(args.model or (HOSTED_MODEL, *HOSTED_FALLBACKS))
    try:
        data = read_models()
    except (OSError, ValueError, HTTPException) as exc:
        print(f"FAIL could not read the model list: {type(exc).__name__}")
        return 1
    ok, lines = verdict(data, models)
    print("\n".join(lines))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
