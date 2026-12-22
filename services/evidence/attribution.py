"""Check which helper owns each OpenShell source line in one visit."""

import argparse
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

if __name__ == "__main__" and not __package__:
    # Allow isolated execution from a checkout without installing the project.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from services.evidence import collector, receipts

_OCSF = {"ocsf-events.json", "sandbox-logs.txt", "gateway-ocsf.jsonl"}
_OUTCOMES = ("attributed", "routine", "no_match", "ambiguous")


@dataclass(frozen=True)
class Attribution:
    attempt: int  # One-based in collection order. Zero denotes the shared gateway file.
    source: str
    outcome: str
    helper_id: str | None = None


def _name(value):
    return isinstance(value, str) and bool(value.strip())


def _binding(rows):
    """The broker records the sandbox in the summary and at watcher start."""
    job = rows[0]
    if job["event"] != "job" or not _name(job.get("helper_id")):
        return None, None
    boxes = set()
    for row in rows:
        if "sandbox" not in row:
            continue
        if (row["layer"], row["event"]) == ("app", "ledger"):
            matches = row.get("job_id") == job["job_id"]
        elif (row["layer"], row["event"]) == ("approver", "start"):
            matches = row.get("picture_path") == job["picture_path"]
        else:
            continue
        if not matches or not _name(row["sandbox"]):
            return None, None
        boxes.add(row["sandbox"])
    if len(boxes) > 1:
        return None, None
    return job["helper_id"], next(iter(boxes), None)


def _requests(rows, owners, conflicts):
    """Only a joined guard decision can connect an API request to a sandbox."""
    guards = defaultdict(list)
    counts = Counter()
    for row in rows:
        key = row.get("request_id")
        if not _name(key):
            continue
        if row["layer"] == "gateway":
            counts[key] += 1
        elif row["layer"] == "guard" and row.get("joined") and row.get("gateway_ocsf_source"):
            guards[key].append(row)
    for row in rows:
        if row["layer"] != "gateway" or not _name(key := row.get("request_id")):
            continue
        if counts[key] > 1 or len(guards[key]) > 1:
            yield row["source"], ("ambiguous", None)
        elif guards[key]:
            (guard,) = guards[key]
            box = guard.get("sandbox")
            if (
                guard["gateway_ocsf_source"] == row["source"]
                and guard.get("gateway_join_rule") == "correlation_uid"
                and guard.get("method") == row.get("operation")
                and _name(box)
                and owners.get(box)
            ):
                helpers = owners[box]
                if helpers & conflicts:
                    yield row["source"], ("ambiguous", None)
                else:
                    (helper,) = helpers
                    yield row["source"], ("attributed", helper)


def _match(row, index, helper, box, conflict, calls, requests):
    reason = row.get("unjoined_reason", row.get("gap"))
    if reason in ("overlapping_calls", "ambiguous_mirror", "conflicting_helper_id"):
        return "ambiguous", None
    if row["event"] == "gap" and row.get("routine") is True:
        return "routine", None
    if reason or row["event"] == "gap":
        return "no_match", None
    if row["layer"] == "gateway":
        return requests.get(row["source"], ("no_match", None))
    if not helper:
        return "no_match", None
    if conflict or row.get("helper_id", helper) != helper:
        return "ambiguous", None
    if row.get("origin") == "sandbox" and (box or "helper_id" in row):
        return "attributed", helper

    # The collector already checked the command, target and proposal. A fresh
    # window can veto that join across attempts, never create a missing join.
    if row.get("joined") is True:
        event = row.copy()  # _window records its refusal on the event.
        call = collector._window(calls, event)
        if event.get("unjoined_reason") == "overlapping_calls":
            return "ambiguous", None
        if (
            call
            and call["attempt"] == index
            and call["source"] == row.get("call_source")
            and call["tool_call_id"] == row.get("tool_call_id")
            and call.get("helper_id", helper) == helper
            and row["source"] in call["partners"]
        ):
            return "attributed", helper
    return "no_match", None


def attribute(record: list[dict]) -> list[Attribution]:
    """Read collect() output, concatenated in attempt order for a multi-helper visit.

    Use the sandbox's helper tag or its unique job binding first. Otherwise require
    a gateway request joined to a bound guard decision, or a collector-approved
    tool call whose window is unique across the visit. Run one proof action at a
    time. Conflicts and overlaps cannot supply a helper, even for a mirrored line.

    Count both sources of a mirror, each once. Only collector-marked gaps are
    routine. A diagnostic about an existing line does not add a second line.
    """
    attempts = []
    calls = []
    for row in record:
        if not attempts or row["source"] == "job.json":
            attempts.append([])
        attempts[-1].append(row)
        if row["event"] == "call" or row.get("blocks_window"):
            calls.append(row | {"attempt": len(attempts)})

    owners = defaultdict(set)
    boxes = defaultdict(set)
    bindings = [_binding(rows) for rows in attempts]
    for helper, box in bindings:
        if box:
            owners[box].add(helper)
            boxes[helper].add(box)
    conflicts = {helper for helper, names in boxes.items() if len(names) > 1}
    for helpers in owners.values():
        if len(helpers) > 1:
            conflicts.update(helpers)

    lines = {}
    for index, rows in enumerate(attempts, 1):
        helper, box = bindings[index - 1]
        requests = dict(_requests(rows, owners, conflicts))
        for row in rows:
            filename, _, number = row["source"].partition(":")
            if filename not in _OCSF or not number:
                continue
            outcome, actor = _match(row, index, helper, box, helper in conflicts, calls, requests)
            for source in (row["source"], row.get("sandbox_source")):
                if not source:
                    continue
                # The broker copies one gateway log for the entire visit.
                number = 0 if source.startswith("gateway-ocsf.jsonl:") else index
                key = number, source
                if key in lines:
                    previous = lines[key]
                    if row["event"] == "gap" or outcome == "no_match":
                        continue
                    if previous.outcome == "ambiguous" or previous.helper_id not in (None, actor):
                        lines[key] = Attribution(number, source, "ambiguous")
                        continue
                lines[key] = Attribution(number, source, outcome, actor)
    return list(lines.values())


def _read(folder):
    saved = folder / "records.json"
    if saved.exists():
        chain = collector._json(saved.read_text())
        if receipts.verify(chain, (folder / "HEAD").read_text().strip()):
            raise ValueError("Invalid evidence chain")
        return [link["record"] for link in chain]

    gateway = folder / "gateway"
    if (folder / "gateway-ocsf.jsonl").exists():
        gateway = folder
    attempts = folder / "attempts"
    paths = sorted(attempts.iterdir()) if attempts.is_dir() else [folder]
    rows = []
    for path in paths:
        rows.extend(collector.collect(path, gateway if gateway.is_dir() else None))
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--check", action="store_true", required=True)
    args = parser.parse_args(argv)
    try:
        rows = _read(args.folder)
        lines = attribute(rows)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        print("Cannot read evidence.", file=sys.stderr)
        return 1
    counts = Counter(line.outcome for line in lines)
    helpers = Counter(line.helper_id for line in lines if line.helper_id)
    for helper, count in sorted(helpers.items()):
        print(f"helper {helper}={count}")
    print(" ".join(f"{key}={counts[key]}" for key in _OUTCOMES))
    # A corrupt file can have a valid prefix. File gaps have no line number.
    if any(r["source"] in _OCSF and r.get("gap") != "missing" for r in rows):
        print("Incomplete OpenShell log.", file=sys.stderr)
        return 1
    return int(not lines or counts["no_match"] > 0 or counts["ambiguous"] > 0)


if __name__ == "__main__":
    sys.exit(main())
