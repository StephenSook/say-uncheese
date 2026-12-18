"""Verify saved withdrawals without importing the product or running Git."""

import argparse
import json
import re
import stat
import sys
from collections import Counter
from contextlib import redirect_stderr
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parent
DOMAIN = b"say-uncheese/evidence/v1"
FILES = {"HEAD", "records.json", "receipt.json", "controls.json", "attempts.jsonl"}
INPUTS = {
    "services/renderer_py/render.py",
    "services/ledger/ledger.py",
    "services/ledger/receipt.py",
    "services/guard/guard.py",
}
MANIFEST = {
    "schema",
    "run_id",
    "scenario",
    "build",
    "started_at",
    "finished_at",
    "complete",
    "inputs",
    "files",
}
CONTROLS = {"old-permission", "delivery-verifier"}
BUILD = re.compile("[0-9a-fA-F]{40}")


def _link(previous, record):
    body = json.dumps(
        record, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode()
    digest = sha256()
    for part in (previous, body):
        digest.update(len(part).to_bytes(8, "big"))
        digest.update(part)
    return digest.digest()


def verify_chain(chain, stored_head=None):
    """Match receipts.verify, including its first broken index."""
    if not isinstance(chain, list):
        return 0, "changed"
    previous = DOMAIN
    for index, entry in enumerate(chain):
        if not isinstance(entry, dict):
            return index, "changed"
        if entry.get("previous") != previous.hex():
            return index, "order"
        try:
            previous = _link(previous, entry["record"])
        except (KeyError, ValueError, TypeError, RecursionError):
            return index, "changed"
        if entry.get("hash") != previous.hex():
            return index, "changed"
    if stored_head is not None and previous.hex() != stored_head:
        return len(chain), "order"
    return None


def require(condition):
    if not condition:
        raise ValueError("invalid evidence")


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs))
    return obj


def loads(data):
    return json.loads(data.decode(), object_pairs_hook=unique, parse_constant=reject_constant)


def reject_constant(value):
    raise ValueError(value)


def text(value):
    return isinstance(value, str) and bool(value.strip())


def valid_id(name):
    return (
        text(name)
        and name.isprintable()
        and name not in (".", "..")
        and "/" not in name
        and "\\" not in name
    )


def utc(value):
    require(
        re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|\+00:00)", value, re.ASCII)
    )
    return datetime.fromisoformat(value)


def read_folder(folder):
    require(stat.S_ISDIR(folder.lstat().st_mode) and valid_id(folder.name))
    paths = list(folder.iterdir())
    require(all(stat.S_ISREG(p.lstat().st_mode) for p in paths))
    data = {p.name: p.read_bytes() for p in paths}
    run = loads(data.pop("run.json"))
    require(isinstance(run, dict) and run.keys() == MANIFEST)
    require(run["schema"] == "say-uncheese/run/v1" and run["run_id"] == folder.name)
    require(text(run["scenario"]) and type(run["complete"]) is bool)
    require(utc(run["started_at"]) <= utc(run["finished_at"]))
    require(FILES <= data.keys())
    require(run["files"] == {name: sha256(body).hexdigest() for name, body in data.items()})
    chain = loads(data["records.json"])
    require(re.fullmatch(rb"[0-9a-f]{64}\n", data["HEAD"]))
    require(verify_chain(chain, data["HEAD"][:-1].decode()) is None)
    return run, [link["record"] for link in chain], data


def check_events(records, receipt):
    """Index actual ledger commits, independently of the receipt's counts."""
    seen = set()
    versions = set()
    events = {}
    loaded = False
    for index, record in enumerate(records):
        layer, event = record["layer"], record["event"]
        require(text(layer) and text(event) and text(record["source"]))
        require(record["time_ms"] is None or type(record["time_ms"]) is int)
        version = record.get("version")
        for key in (
            "version",
            "ledger_version",
            "version_id",
            "old_version_id",
            "replacement_version_id",
            "replaces",
        ):
            value = record.get(key)
            if value is not None:
                require(type(value) is int and value > 0)
                versions.add(value)
        for key in ("version", "ledger_version", "version_id", "request_id", "operation_id"):
            value = record.get(key)
            if value is None:
                continue
            require(text(value) or type(value) is int)
            identity = (layer, event, key, value)
            if (layer, event) == ("ledger", "authorize") and key in (
                "version",
                "version_id",
                "ledger_version",
            ):
                identity += (record["revision"],)
            if identity in seen:
                return "duplicate"
            seen.add(identity)
        if (
            (layer, event) == ("openshell_policy", "LOADED")
            and record.get("origin") == "sandbox"
            and "unjoined_reason" not in record
        ):
            loaded = True
        if layer == "ledger":
            revision = record["revision"]
            require(type(revision) is int and revision >= 0)
            if event in ("withdraw", "grant"):
                require(version is None)
                version = revision
            else:
                require(version is not None)
            if event == "authorize":
                # The version and revision were checked together above.
                continue
            if (event, version) in events:
                return "duplicate"
            events[event, version] = (index, revision)

    require(loaded)
    withdrawals = [entry for (kind, _), entry in events.items() if kind == "withdraw"]
    require(len(withdrawals) == 1)
    commit, revision = withdrawals[0]
    known = set()
    for group in ("rows", "S_rows", "U_rows"):
        require(isinstance(receipt[group], list))
        for row in receipt[group]:
            keys = (
                ("old_version_id", "replacement_version_id") if group == "rows" else ("version_id",)
            )
            for key in keys:
                value = row[key]
                require(type(value) is int and value > 0)
                if value in known:
                    return "duplicate"
                known.add(value)

    retired_ids = {
        version
        for (kind, version), (_, rev) in events.items()
        if kind == "supersede" and rev == revision
    }
    require(retired_ids == {row["old_version_id"] for row in receipt["rows"]})
    late = 0
    for row in receipt["rows"]:
        old, new = row["old_version_id"], row["replacement_version_id"]
        require(type(row["withdrawal_revision"]) is int and row["withdrawal_revision"] == revision)
        retired, rev = events["supersede", old]
        queued, new_rev = events["queue", new]
        original, original_rev = events["queue", old]
        require(original < commit < retired < queued and original_rev < revision)
        require(rev == new_rev == revision)
        if ("send", old) in events:
            released, send_rev = events["send", old]
            require(released > commit and send_rev >= revision)
            late += 1
        sent = row["sent_revision"]
        if ("supersede", new) in events:
            retirement, later = events["supersede", new]
            require(retirement > queued and later > revision)
            require(sent is None and row["status"] == "failed")
        if sent is not None:
            released, send_rev = events["send", new]
            require(type(sent) is int and released > queued and send_rev == sent >= revision)
        else:
            require(("send", new) not in events)
    for row in receipt["S_rows"]:
        version = row["version_id"]
        released, sent = events["send", version]
        require(events["queue", version][0] < released < commit)
        require(type(row["sent_revision"]) is int and sent == row["sent_revision"] < revision)
    for row in receipt["U_rows"]:
        require(events["queue", row["version_id"]][0] < commit)
    if versions - known:
        return "unexplained"
    if type(receipt.get("D")) is not int or late != receipt["D"]:
        return "count"
    return None


def check_inputs(run, build, root):
    require(BUILD.fullmatch(run["build"]))
    require(build is None or run["build"] == build)
    inputs = run["inputs"]
    require(isinstance(inputs, dict) and INPUTS <= inputs.keys())
    for name, expected in inputs.items():
        path = root / name
        require(not Path(name).is_absolute() and ".." not in Path(name).parts)
        require(path.resolve(strict=True) == path and path.is_file())
        require(sha256(path.read_bytes()).hexdigest() == expected)


def check_controls(controls):
    require(isinstance(controls, list))
    names = set()
    for item in controls:
        name = item["name"]
        require(text(name) and name not in names)
        names.add(name)
        require(item["passed"] is True)
        if name in CONTROLS:
            require(item["expected"] is True and item["observed"] is True)
        require(type(item["observed"]) is type(item["expected"]))
        require(item["observed"] == item["expected"])
    require(CONTROLS <= names)


def check_snapshots(receipt):
    counts = Counter()
    unchanged = []
    for row in receipt["U_rows"]:
        before, current = row["snapshot_digest"], row["current_digest"]
        for value in (before, current):
            require(value is None or re.fullmatch("[0-9a-f]{64}", value))
        if before is None:
            status = "unknown"
        else:
            status = "unchanged" if before == current else "changed"
        require(row["status"] == status)
        counts[status] += 1
        if status == "unchanged":
            unchanged.append(row["version_id"])
    require(receipt["U_candidates"] == unchanged)
    require(all(type(version) is int for version in receipt["U_candidates"]))
    require(receipt["U"] == counts["unchanged"])
    require(receipt["U_changed"] == counts["changed"])
    require(receipt["U_unknown"] == counts["unknown"])


def check_counts(receipt, complete):
    for key in (
        "K",
        "F",
        "pending",
        "unverified",
        "N",
        "D",
        "failed",
        "S",
        "U",
        "U_changed",
        "U_unknown",
    ):
        require(type(receipt[key]) is int and receipt[key] >= 0)
    require(receipt["S"] == len(receipt["S_rows"]))
    check_snapshots(receipt)
    for row in receipt["rows"]:
        check, status = row["release_check"], row["status"]
        if row["sent_revision"] is None:
            require(check is None and status in ("failed", "pending"))
        elif check is True:
            require(status in ("passed", "unverified"))
        elif check is False:
            require(status == "failed")
        else:
            require(check is None and status == "pending")
    require(receipt["failed"] == receipt["F"])
    counts = Counter(row["status"] for row in receipt["rows"])
    require(receipt["N"] == len(receipt["rows"]))
    for key, status in (
        ("K", "passed"),
        ("F", "failed"),
        ("pending", "pending"),
        ("unverified", "unverified"),
    ):
        require(receipt[key] == counts[status])
    require(sum(receipt[k] for k in ("K", "F", "pending", "unverified")) == receipt["N"])
    if complete:
        require(receipt["pending"] == receipt["unverified"] == receipt["D"] == 0)


def check_attempts(data, run):
    seen = set()
    for line in data.splitlines():
        attempt = loads(line)
        require(attempt["scenario"] == run["scenario"])
        name = attempt["run_id"]
        require(valid_id(name) and name not in seen)
        seen.add(name)
        start = utc(attempt["started_at"])
        if name == run["run_id"]:
            require(start == utc(run["started_at"]))
        require(attempt["outcome"] in ("pass", "fail", "timeout"))
    require(run["run_id"] in seen)


def verify_folder(folder, build=None, root=ROOT):
    """Report the first failed check, including unreadable or malformed input."""
    reason = "hash"
    try:
        run, records, data = read_folder(folder)
        reason = "missing"
        receipt = loads(data["receipt.json"])
        if problem := check_events(records, receipt):
            return problem
        reason = "stale"
        check_inputs(run, build, root)
        reason = "control"
        check_controls(loads(data["controls.json"]))
        reason = "count"
        check_counts(receipt, run["complete"])
        reason = "attempts"
        check_attempts(data["attempts.jsonl"], run)
    except Exception:
        # An unreadable entry must fail its own check and leave siblings visible.
        return reason
    return None


def example(folder, inputs, plant):
    """Write synthetic evidence for the self-test only."""
    stamp = datetime.now(UTC).isoformat()
    records = [
        dict(layer="openshell_policy", event="LOADED", origin="sandbox"),
        dict(layer="ledger", event="queue", version=1, revision=1),
        dict(layer="ledger", event="withdraw", revision=2),
        dict(layer="ledger", event="supersede", version=1, revision=2),
        dict(layer="ledger", event="queue", version=2, revision=2),
        dict(layer="ledger", event="send", version=2, revision=2),
    ]
    row = dict(
        old_version_id=1,
        replacement_version_id=2,
        withdrawal_revision=2,
        sent_revision=2,
        release_check=True,
        status="passed",
    )
    receipt = dict(
        rows=[row],
        N=1,
        K=1,
        F=0,
        failed=0,
        pending=0,
        unverified=0,
        D=0,
        S=0,
        S_rows=[],
        U=0,
        U_rows=[],
        U_changed=0,
        U_unknown=0,
        U_candidates=[],
    )
    controls = [dict(name=name, expected=True, observed=True, passed=True) for name in CONTROLS]
    attempt = dict(run_id=folder.name, scenario="selftest", started_at=stamp, outcome="pass")
    if plant == "release":
        records.pop()
    elif plant == "repeat":
        records.append(records[-1])
    elif plant == "unknown":
        records.append(dict(layer="app", event="card", version=3))
    elif plant == "input":
        inputs = dict.fromkeys(inputs, "0" * 64)
    elif plant == "receipt-code":
        inputs = inputs.copy()
        del inputs["services/ledger/receipt.py"]
    elif plant == "control":
        controls[0]["observed"] = False
    elif plant == "negative":
        controls[0].update(expected=False, observed=False)
    elif plant == "snapshot":
        records.insert(2, dict(layer="ledger", event="queue", version=3, revision=1))
        receipt.update(U=1, U_candidates=[3])
        receipt["U_rows"].append(
            dict(
                version_id=3, snapshot_digest="a" * 64, current_digest="b" * 64, status="unchanged"
            )
        )
    elif plant == "retired":
        records.insert(-1, dict(layer="ledger", event="supersede", version=2, revision=2))
    elif plant == "total":
        receipt["N"] += 1
    elif plant in ("late", "inflated"):
        receipt["D"] += 1
    elif plant == "attempt":
        attempt["outcome"] = "invalid"
    elif plant == "start":
        attempt["started_at"] = (datetime.fromisoformat(stamp) - timedelta(seconds=1)).isoformat()
    elif plant == "unsent":
        records.pop()
        row.update(sent_revision=None, release_check=False, status="failed")
        receipt.update(K=0, F=1, failed=1)
    elif plant in ("reauthorize", "same-revision", "second-send"):
        records.insert(-1, dict(layer="ledger", event="authorize", version=2, revision=2))
        records.insert(-1, dict(layer="ledger", event="grant", revision=3))
        auth_rev = 2 if plant == "same-revision" else 3
        records.insert(-1, dict(layer="ledger", event="authorize", version=2, revision=auth_rev))
        records[-1]["revision"] = row["sent_revision"] = 3
        if plant == "second-send":
            records.append(records[-1] | {"revision": 4})

    previous = DOMAIN
    chain = []
    for index, fields in enumerate(records):
        record = dict(fields, source=f"example:{index}", time_ms=index)
        digest = _link(previous, record)
        chain.append(dict(previous=previous.hex(), record=record, hash=digest.hex()))
        previous = digest
    if plant == "prefix":
        chain.pop()
    folder.mkdir()
    (folder / "HEAD").write_bytes((previous.hex() + "\n").encode())
    for name, value in (
        ("records.json", chain),
        ("receipt.json", receipt),
        ("controls.json", controls),
    ):
        (folder / name).write_bytes((json.dumps(value) + "\n").encode())
    attempts = [attempt]
    if plant == "bad-id":
        attempts.append(attempt | {"run_id": "bad\nPASS other"})
    (folder / "attempts.jsonl").write_bytes(
        b"".join((json.dumps(item) + "\n").encode() for item in attempts)
    )
    run = dict(
        schema="say-uncheese/run/v1",
        run_id=folder.name,
        scenario="renamed" if plant == "scenario" else "selftest",
        build="a" * 40,
        started_at=stamp,
        finished_at=stamp,
        complete=plant != "inflated",
        inputs=inputs,
        files={p.name: sha256(p.read_bytes()).hexdigest() for p in folder.iterdir()},
    )
    (folder / "run.json").write_bytes(json.dumps(run).encode())
    if plant == "file":
        (folder / "receipt.json").write_bytes(b"{}")


def selftest():
    cases = {
        "valid": None,
        "file": "hash",
        "prefix": "hash",
        "release": "missing",
        "repeat": "duplicate",
        "unknown": "unexplained",
        "input": "stale",
        "receipt-code": "stale",
        "scenario": "attempts",
        "control": "control",
        "negative": "control",
        "snapshot": "count",
        "retired": "missing",
        "inflated": "count",
        "total": "count",
        "late": "count",
        "attempt": "attempts",
        "bad-id": "attempts",
        "start": "attempts",
        "unsent": "count",
        "reauthorize": None,
        "same-revision": "duplicate",
        "second-send": "duplicate",
    }
    passed = 0
    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        inputs = {}
        for name in INPUTS:
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(name.encode())
            inputs[name] = sha256(path.read_bytes()).hexdigest()
        for plant, expected in cases.items():
            folder = root / plant
            example(folder, inputs, plant)
            actual = verify_folder(folder, root=root)
            if actual == expected:
                passed += 1
            else:
                print(f"{plant}: expected {expected}, got {actual}")
    invalid = [
        ["--build", "bad"],
        ["--build", "a" * 40, "--build", "a" * 40],
        ["--selftest", "folder"],
    ]
    for argv in invalid:
        with redirect_stderr(StringIO()):
            try:
                parse_args(argv)
            except SystemExit as error:
                passed += error.code == 2
    total = len(cases) + len(invalid)
    print(f"selftest: {passed} of {total} passed")
    return int(passed != total)


def build_sha(value):
    if not BUILD.fullmatch(value):
        raise argparse.ArgumentTypeError("expected 40 hex digits")
    return value


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--selftest", action="store_true")
    parser.add_argument("--build", type=build_sha, action="append")
    parser.add_argument("folders", nargs="*", type=Path)
    if "--selftest" in argv and len(argv) != 1:
        parser.error("use --selftest alone")
    args = parser.parse_args(argv)
    if args.build:
        if len(args.build) != 1:
            parser.error("use --build only once")
        args.build = args.build[0]
    return args


def main():
    args = parse_args(sys.argv[1:])
    if args.selftest:
        return selftest()
    folders = args.folders
    if not folders:
        try:
            parent = ROOT / "evidence/runs"
            require(stat.S_ISDIR(parent.lstat().st_mode))
            folders = sorted(parent.iterdir())
        except (OSError, ValueError):
            folders = []
    if not folders:
        print("FAIL evidence/runs: missing")
        print("0 passed, 0 failed")
        return 1
    failed = 0
    for folder in folders:
        name = folder.name
        if not re.fullmatch(r"[\w.-]+", name, re.ASCII):
            name = ascii(name)
        if reason := verify_folder(folder, args.build, root=ROOT):
            print(f"FAIL {name}: {reason}")
            failed += 1
        else:
            print(f"PASS {name}")
    print(f"{len(folders) - failed} passed, {failed} failed")
    return int(failed > 0)


if __name__ == "__main__":
    raise SystemExit(main())
