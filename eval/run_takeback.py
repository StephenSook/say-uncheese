"""Record a visitor on the worker, or check copied visits with Python alone."""

import argparse
import json
import os
import re
import signal
import sqlite3
import sys
import time
from collections import Counter
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import Request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import verify_evidence as base  # noqa: E402
from verify_evidence import require  # noqa: E402

DEFAULT = ROOT / "evidence/takeback"
PLAN = ("eval/PREREG.md", "eval/takeback_cases.json")
APPROVAL, RECEIPT = 600, 120
TOTALS = "NKFUDS"
HELPERS = {"helper-1", "helper-2", "helper-3"}
PLAIN = {"envelope-v1", "tag-v1"}
COUNTERS = ("requests", "completed", "closed_client", "closed_server", "bytes_sent")
STOP = {"release-changed", "service-down", "model-credit"}
STAMP = re.compile(r"[0-9]{8}T[0-9]{6}\.[0-9]{6}Z")


def cases():
    hashes = "".join(f"{sha256((ROOT / p).read_bytes()).hexdigest()}  {p}\n" for p in PLAN)
    require(hashes.encode() == (ROOT / "eval/PREREG.sha256").read_bytes())
    order = base.loads((ROOT / PLAN[1]).read_bytes())
    require(Counter(order) == {"downloading": 10, "one-out": 10, "all-made": 10})
    return order


def opened(row):
    return (
        all(type(row[k]) is int and row[k] >= 0 for k in (*COUNTERS, "size"))
        and row["requests"] == 1
        and row["completed"] == row["closed_client"] == row["closed_server"] == 0
        and 0 < row["bytes_sent"] < row["size"]
        and row["helper"] in HELPERS
    )


def reached(case, proof):
    if case == "downloading":
        return bool(proof["download"]) and opened(proof["download"])
    if case == "one-out":
        return len(proof["released"]) == 1
    return len(proof["finished"]) == 6 and set(proof["finished"]) == proof["pictures"].keys()


def confirm(case, proof):
    # A take-back can itself cause card.failed. Only the poll proves the case.
    poll = [r for r in proof["replay"] if r[0] <= proof["cursor"]]
    at_poll = dict(
        proof,
        released=[c for _, n, c in poll if n == "card.released"],
        finished=[c for _, n, c in poll if n in ("card.made", "card.failed")],
    )
    finished = [c for _, name, c in proof["replay"] if name in ("card.made", "card.failed")]
    released = [c for _, name, c in proof["replay"] if name == "card.released"]
    seq = [i for i, _, _ in proof["replay"]]
    if not (
        reached(case, at_poll)
        and 0 < proof["cursor"] < proof["commit"]
        and seq == sorted(set(seq))
        and all(0 < i < proof["commit"] for i in seq)
        and proof["missing_before"] == released[len(at_poll["released"]) :]
        and released == proof["released"]
        and finished == proof["finished"]
    ):
        raise Missed


def cut_seen(records):
    seen = next(r["download"] for r in records if r["event"] == "observation")
    return seen is None or any(
        r["event"] == "download.cut"
        and r["helper"] == seen["helper"]
        and opened(r)
        and r["size"] == seen["size"]
        and r["bytes_sent"] >= seen["bytes_sent"]
        for r in records
    )


def card_id(value):
    require(re.fullmatch("c[1-9][0-9]*", value))
    return int(value[1:])


def counts(records, receipt, case):
    """Compare the ledger sequence with two snapshots of public downloads."""
    (proof,) = [r for r in records if r["event"] == "observation"]
    pictures, plain = proof["pictures"], proof["plain"]
    require(Counter(pictures.values()) == dict.fromkeys(HELPERS, 2))
    require(len(plain) == 2 and set(plain.values()) == PLAIN)
    require(not pictures.keys() & plain.keys())
    require(set(proof["finished"]) <= pictures.keys())
    confirm(case, proof)
    (commit,) = [
        r for r in records if r["layer"] == "broker" and r["event"] == "takeback.committed"
    ]
    require(commit["revision"] == proof["revision"])
    if receipt["takeback"] == "complete":
        require(receipt["state"] == "done")
    else:
        require(receipt["state"] in ("failed", "ready"))
        require(receipt["takeback"] in ("incomplete", "superseded"))

    ledger = [r for r in records if r["layer"] == "ledger"]
    seq = [int(r["source"].split(":")[-1]) for r in ledger]
    require(seq == sorted(set(seq)))
    (cut,) = [i for i, r in enumerate(ledger) if r["event"] == "withdraw"]
    require(ledger[cut]["revision"] == proof["revision"])
    queued = {f"c{r['version']}": r for r in ledger if r["event"] == "queue"}
    for row in queued.values():
        for digest in (row["digest"], row["snapshot"]):
            require(digest is None or re.fullmatch("[0-9a-f]{64}", digest))
    old = {k for k, r in queued.items() if r["picture"]}
    items = {k for k, r in queued.items() if not r["picture"] and r["replaces"] is None}
    new = {k: f"c{r['replaces']}" for k, r in queued.items() if r["replaces"] is not None}
    require(old == pictures.keys() and items == plain.keys())
    require(
        new
        == {f"c{r['replacement_version_id']}": f"c{r['old_version_id']}" for r in receipt["rows"]}
    )

    def sends(rows):
        return {f"c{r['version']}" for r in rows if r["event"] == "send"}

    early, late = sends(ledger[:cut]), sends(ledger[cut + 1 :])
    require(items <= early and early <= old | items)
    require(set(new.values()) == old - early)
    require(len(proof["released"]) <= 1 and set(proof["released"]) == old & early)
    require({f"c{r['version_id']}" for r in receipt["S_rows"]} == old & early)
    require({f"c{r['version_id']}" for r in receipt["U_rows"]} == items)
    for row in receipt["U_rows"]:
        item = queued[f"c{row['version_id']}"]
        require(
            row["snapshot_digest"] == item["snapshot"] and row["current_digest"] == item["digest"]
        )
    clean = {k for k in new if queued[k]["checked"] is True}
    require(clean <= late)
    require(
        clean
        == {f"c{r['replacement_version_id']}" for r in receipt["rows"] if r["status"] == "passed"}
    )
    same = {k: queued[k]["snapshot"] == queued[k]["digest"] for k in items}
    said = {r["card"]: r["state"] for r in receipt["cards"] if r["card"] in items}
    require(said == {k: "unchanged" if v else "changed" for k, v in same.items()})
    ledger_counts = dict(
        N=len(old - early),
        K=len(clean),
        F=len(new) - len(clean),
        U=sum(same.values()),
        D=len(old & late),
        S=len(old & early),
    )

    before, after = proof["before"], proof["after"]
    require(
        len(receipt["cards"]) == len(after)
        and {r["card"] for r in receipt["cards"]} == after.keys() == queued.keys()
    )
    returned = {k for k, v in after.items() if v is not None}
    require(before.keys() == old | items and returned == early | (old & late) | clean)
    available = {k for k, v in before.items() if v is not None}
    missing = set(proof["missing_before"])
    require(available == early - missing)
    sent = available | missing
    for k in returned:
        require(re.fullmatch("[0-9a-f]{64}", after[k]) and after[k] == queued[k]["digest"])
    for k in available:
        require(before[k] == (queued[k]["snapshot"] if k in items else after[k]))
    replacements = after.keys() - pictures.keys() - plain.keys()
    file_counts = dict(
        N=len(pictures.keys() - sent),
        K=len(replacements & returned),
        F=len(replacements - returned),
        U=sum(before[k] == after[k] for k in plain),
        D=len((pictures.keys() & returned) - sent),
        S=len(pictures.keys() & sent),
    )
    reported = {k: receipt[k] for k in TOTALS}
    reported["F"] += receipt["pending"] + receipt["unverified"]
    require(file_counts == ledger_counts == reported)
    return file_counts


def failure(receipt, values, records):
    if receipt["takeback"] != "complete" or values["F"]:
        return "not-complete"
    if not cut_seen(records):
        return "case-not-reached"
    return "late-release" if values["D"] else None


def checked_folder(folder, build):
    run, records, data = base.read_folder(folder)
    receipt = base.loads(data["receipt.json"])
    problem = base.verify_folder(folder, build)
    if problem:
        # A superseded withdrawal can end before the first policy push.
        # Keep the failed visit without claiming that a policy loaded.
        require(problem == "missing" and not run["complete"])
        require(receipt["takeback"] in ("incomplete", "superseded"))
        require(not any(r["layer"] == "openshell_policy" for r in records))
        retired = [r["version"] for r in records if r["event"] == "supersede"]
        require(sorted(retired) == sorted(r["old_version_id"] for r in receipt["rows"]))
        base.check_inputs(run, build, ROOT)
        base.check_controls(base.loads(data["controls.json"]))
        base.check_counts(receipt, False)
        base.check_attempts(data["attempts.jsonl"], run)
    return run, records, receipt


def totals(root):
    order = cases()
    result = dict.fromkeys(TOTALS, 0)
    result.update(attempts=0, passed=0, uncounted=0, build=None, stopped=None)
    require(root.is_dir() and not root.is_symlink())
    for folder in sorted(root.iterdir()):
        if folder.name == "summary.json":
            require(folder.is_file() and not folder.is_symlink())
            continue
        require(
            not result["stopped"]
            and STAMP.fullmatch(folder.name)
            and folder.is_dir()
            and not folder.is_symlink()
        )
        log = folder / "attempts.jsonl"
        require(not log.is_symlink() and log.is_file())
        (line,) = log.read_bytes().splitlines()
        row = base.loads(line)
        case = order[result["attempts"]]
        result["attempts"] += 1
        require(type(row["number"]) is int and row["number"] == result["attempts"])
        require(
            row["run_id"] == folder.name
            and row["case"] == case
            and row["scenario"] == "takeback-" + case
        )
        base.utc(row["started_at"])
        require(base.BUILD.fullmatch(row["build"]))
        result["build"] = result["build"] or row["build"]
        require(row["build"] == result["build"])
        passed = row["outcome"] == "pass"
        reason = row.get("reason")
        if not passed:
            require(
                (row["outcome"] == "timeout" and reason == "timeout")
                or (
                    row["outcome"] == "fail"
                    and reason
                    in STOP
                    | {
                        "case-not-reached",
                        "visit-failed",
                        "interrupted",
                        "late-release",
                        "not-complete",
                    }
                )
            )
            if reason in STOP:
                result["stopped"] = reason
            if set(folder.iterdir()) == {log}:
                require(reason not in ("late-release", "not-complete"))
                result["uncounted"] += 1
                continue
        else:
            require(reason is None)
        run, records, receipt = checked_folder(folder, result["build"])
        require(run["complete"] == passed and run["scenario"] == row["scenario"])
        values = counts(records, receipt, case)
        require(reason in STOP or reason == failure(receipt, values, records))
        result["passed"] += passed
        for key in TOTALS:
            result[key] += values[key]
    require(result["attempts"])
    if result["uncounted"] == result["attempts"]:
        result.update(dict.fromkeys(TOTALS))
    return result


def report(root, summary=False):
    try:
        line = json.dumps(totals(root), sort_keys=True) + "\n"
        path = root / "summary.json"
        if summary:
            path.write_text(line, encoding="utf-8")
        elif path.exists():
            require(path.read_bytes() == line.encode())
        print(line, end="")
        return 0
    except Exception:
        print("Invalid or missing take-back evidence", file=sys.stderr)
        return 1


class Missed(Exception):
    pass


class Halt(Exception):
    pass


@contextmanager
def limit(seconds):
    """Bound the whole phase, including slow calls and response reads."""

    def expired(*_):
        raise TimeoutError

    previous = signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def health(scene, build, room=None):
    try:
        if scene.installed_release() != build:
            raise ValueError
    except Exception:
        raise Halt("release-changed") from None
    if not scene.services_active():
        raise Halt("service-down")
    if room:
        path = room / "model-requests.jsonl"
        if path.exists():
            for line in path.read_bytes().splitlines():
                answers = [
                    t["status"]
                    for t in base.loads(line).get("tries", [])
                    if t["status"] is not None
                ]
                if answers and answers[-1] == 402 and not any(200 <= s < 300 for s in answers):
                    raise Halt("model-credit")


def wait_idle():
    """Run under the worker unit before starting a visit."""
    from eval import run_core_scene as scene

    host = os.environ["SAY_UNCHEESE_PICTURE_HOST"]
    require(host.startswith("pictures."))
    require(os.environ.get("SAY_UNCHEESE_HELPER_COUNT", "3") == "3")
    require(os.environ.get("SAY_UNCHEESE_MODEL_ROUTE") == "requesty")
    url = "https://api." + host.removeprefix("pictures.") + "/status.json"
    build = scene.installed_release()
    with limit(2100):
        while True:
            health(scene, build)
            with scene._OPENER.open(url, timeout=10) as response:
                count = base.loads(response.read())["workshops_open"]
            require(type(count) is int and count >= 0)
            if count == 0:
                return
            time.sleep(5)


def card(scene, api, name):
    card_id(name)
    req = Request(api.url + "/cards/" + name, headers={"Authorization": "Bearer " + api.token})
    try:
        with scene._OPENER.open(req, timeout=RECEIPT) as response:
            body = response.read()
            require(body)
            return sha256(body).hexdigest()
    except HTTPError as error:
        error.close()
        if error.code != 404:
            raise
        return None


def wait_case(scene, api, picture, asset, case, room, build):
    proof = dict(
        layer="api",
        source="events",
        event="observation",
        time_ms=None,
        pictures={},
        plain={},
        released=[],
        finished=[],
        download=None,
        cursor=0,
    )
    require(api.call("/grant")["granted"] is True)
    approved = set()
    while True:
        for row in api.call(f"/events?after={proof['cursor']}&wait=0.25"):
            require(row["seq"] == proof["cursor"] + 1)
            proof["cursor"] += 1
            data, name = row["data"], row["name"]
            if name == "access.requested":
                require(
                    data["helper"] in HELPERS
                    and data["host"] == picture.host
                    and data["path"] == "/p/" + asset
                    and data["method"] == "GET"
                    and data["binary"] == scene.WORKER
                )
                # The plain items are ready before helpers request the picture.
                if not approved:
                    proof["before"] = {
                        k: card(scene, api, k) for k in [*proof["plain"], *proof["pictures"]]
                    }
                require(api.call("/approve", {"request": data["request"]})["approved"] is True)
                approved.add(data["helper"])
            elif name == "card.queued":
                card_id(data["card"])
                if data["picture"]:
                    proof["pictures"][data["card"]] = data["helper"]
                else:
                    proof["plain"][data["card"]] = data["template"]
            elif name in ("card.made", "card.failed"):
                proof["finished"].append(data["card"])
            elif name == "card.released":
                proof["released"].append(data["card"])
                proof["before"][data["card"]] = card(scene, api, data["card"])
        health(scene, build, room)
        if case == "downloading" and approved:
            report = picture.admin.counters(asset)
            for helper in approved:
                if helper in report["helpers"]:
                    row = report["helpers"][helper]
                    sample = dict(helper=helper, size=picture.size, **{k: row[k] for k in COUNTERS})
                    if opened(sample):
                        proof["download"] = sample
                        break
        if reached(case, proof):
            return proof
        if api.call("/receipt")["state"] in ("failed", "ready"):
            # The last events may have arrived just after the poll.
            if not api.call(f"/events?after={proof['cursor']}&wait=0"):
                raise Missed


def ledger_evidence(scene, room, digest):
    from services.ledger.receipt import RELEASE_PROTOCOL

    rows = scene.ledger_rows(room, digest)
    # Event rows carry no file hashes. Join each queue to its immutable version
    # and the withdrawal snapshot, without opening a writable ledger.
    with closing(
        sqlite3.connect((room / "ledger.db").resolve().as_uri() + "?mode=ro", uri=True)
    ) as db:
        versions = {
            v: dict(
                digest=d,
                snapshot=s,
                replaces=old,
                picture=bool(used),
                checked=check == 1 and protocol == RELEASE_PROTOCOL,
            )
            for v, d, s, old, used, check, protocol in db.execute(
                """
              SELECT v.id,v.digest,s.digest,v.replaces,
                EXISTS(SELECT 1 FROM dependencies d WHERE d.version=v.id AND d.asset=?),
                v.release_check,v.release_protocol
              FROM versions v LEFT JOIN withdrawal_snapshots s ON v.id=s.version_id""",
                (digest,),
            )
        }
    for row in rows:
        if row["event"] == "queue":
            row.update(versions[row["version"]])
    return rows


def broker_evidence(scene, room, api, digest, revision):
    rows = scene.broker_rows(room, api.wid, digest, revision)
    (commit,) = [r for r in rows if r["event"] == "takeback.committed"]
    yield {key: commit[key] for key in ("event", "layer", "time_ms", "source", "revision")}
    for row in rows:
        if row["event"] not in ("download.cut", "download.none_open"):
            continue
        if row["event"] == "download.cut" and row["helper"] in HELPERS:
            evidence = row["evidence"]
            yield dict(
                layer="broker",
                event=row["event"],
                source=row["source"],
                time_ms=row["time_ms"],
                helper=row["helper"],
                size=evidence["size"],
                **{k: evidence["before"][k] for k in COUNTERS},
            )
        load = row["evidence"].get("load", {})
        if (
            load.get("layer") == "openshell_policy"
            and load.get("event") == "LOADED"
            and load.get("origin") == "sandbox"
            and "unjoined_reason" not in load
        ):
            yield dict(
                layer="openshell_policy",
                event="LOADED",
                origin="sandbox",
                source=row["source"],
                time_ms=load["time_ms"],
            )


def takeback(api):
    try:
        reply = api.call("/takeback")
    except HTTPError as error:
        # The API can time out its worker socket before the withdrawal ends.
        # Check the existing operation. Never post a second withdrawal.
        if error.code != 503:
            raise
        error.close()
        state = api.call("/receipt")["state"]
        while state == "taking_back":
            time.sleep(1)
            state = api.call("/receipt")["state"]
        require(state in ("done", "ready", "failed"))
        return None
    require(reply["status"] in ("complete", "incomplete", "superseded"))
    return reply


def read_receipt(scene, api, proof, reply):
    raw = api.call("/receipt")
    while raw["state"] not in ("done", "failed", "ready"):
        time.sleep(0.25)
        raw = api.call("/receipt")
    require(reply is None or raw["takeback"] == reply["status"])
    # Exclude the sender and any later additions to the public API.
    keys = "state takeback failed pending unverified U_changed U_unknown U_candidates".split()
    receipt = {k: raw[k] for k in [*keys, *TOTALS]}
    for group, fields in {
        "rows": (
            "old_version_id replacement_version_id withdrawal_revision "
            "sent_revision release_check status"
        ),
        "S_rows": "version_id sent_revision",
        "U_rows": "version_id snapshot_digest current_digest status",
        "cards": "card state",
    }.items():
        receipt[group] = [{k: r[k] for k in fields.split()} for r in raw[group]]
    for r in receipt["cards"]:
        require(
            r["state"]
            in {"already_sent", "failed", "rebuilt", "not_rebuilt", "unchanged", "changed"}
        )
    proof["after"] = {r["card"]: card(scene, api, r["card"]) for r in receipt["cards"]}
    events = api.call("/events?after=0&wait=0")
    commits = [r for r in events if r["name"] == "takeback.committed"]
    if len(commits) != 1 or any(r["seq"] != i for i, r in enumerate(events, 1)):
        raise Missed
    proof.update(commit=commits[0]["seq"], revision=commits[0]["data"]["revision"])
    require(reply is None or proof["revision"] == reply["revision"])
    proof["replay"] = [
        [r["seq"], r["name"], r["data"]["card"]]
        for r in events[: proof["commit"] - 1]
        if r["name"] in ("card.made", "card.failed", "card.released")
    ]
    proof["missing_before"] = []
    for seq, name, key in proof["replay"]:
        if seq > proof["cursor"]:
            if name == "card.released":
                proof["released"].append(key)
                proof["missing_before"].append(key)
            else:
                proof["finished"].append(key)
    return receipt


def create_workshop(scene, host, build):
    # An expired room can still hold the workshop slot during cleanup.
    with limit(600):
        while True:
            health(scene, build)
            try:
                return scene.Visitor(host)
            except HTTPError as error:
                error.close()
                if error.code != 503:
                    raise
            time.sleep(5)


def visit(scene, work, attempt, api, picture, background):
    from services.evidence.run_folder import write_run

    asset = api.call("/picture", png=scene.drawing())["asset_id"]
    digest = picture.data_sha256
    root = Path(os.environ["SAY_UNCHEESE_EVIDENCE_ROOT"])
    (room,) = [
        p.parent
        for p in root.glob("tmp*/teardown.json")
        if base.loads(p.read_bytes()).get("workshop") == api.wid
    ]
    require(base.loads((room / "teardown.json").read_bytes())["origin"] == asset)
    build = attempt["build"]
    try:
        try:
            with limit(APPROVAL):
                proof = wait_case(scene, api, picture, asset, attempt["case"], room, build)
        except TimeoutError:
            raise Missed from None
        with limit(scene.TAKEBACK_SECONDS):
            reply = takeback(api)
        with limit(RECEIPT):
            receipt = read_receipt(scene, api, proof, reply)
    except Exception:
        health(scene, build, room)
        raise
    records = [
        proof,
        *ledger_evidence(scene, room, digest),
        *broker_evidence(scene, room, api, digest, proof["revision"]),
    ]
    values = counts(records, receipt, attempt["case"])
    checks = scene.controls(work, digest)
    reason = failure(receipt, values, records)
    try:
        health(scene, build, room)
    except Halt as error:
        reason = str(error)
    passed = reason is None
    outcome = dict(outcome="pass") if passed else dict(outcome="fail", reason=reason)
    with TemporaryDirectory(dir=work) as tmp:
        folder = Path(tmp) / attempt["run_id"]
        write_run(
            folder,
            build=build,
            scenario=attempt["scenario"],
            started_at=attempt["started_at"],
            finished_at=datetime.now(UTC).isoformat(),
            complete=passed,
            records=records,
            receipt=receipt,
            controls=checks,
            attempts=[attempt | outcome],
            inputs={p: sha256((ROOT / p).read_bytes()).hexdigest() for p in base.INPUTS},
        )
        checked_folder(folder, build)
        private = [
            api.wid,
            api.token,
            asset,
            picture.admin.token,
            background.admin.token,
            str(work),
            str(room),
        ]
        for path in folder.iterdir():
            text = path.read_text()
            require(not scene.PRIVATE.search(text) and all(v not in text for v in private))
        scene._publish(folder, work / "public" / folder.name)
    return 2 if reason in STOP else int(not passed)


def log_failure(work, attempt, reason):
    from services.evidence.run_folder import _publish

    outcome = "timeout" if reason == "timeout" else "fail"
    with TemporaryDirectory(dir=work) as tmp:
        path = Path(tmp) / "attempts.jsonl"
        path.write_text(json.dumps(dict(attempt, outcome=outcome, reason=reason)) + "\n")
        _publish(Path(tmp), work / "public" / attempt["run_id"])


def recover(work, stamp, number):
    order = cases()
    require(STAMP.fullmatch(stamp) and 1 <= number <= len(order))
    row = base.loads((work / "attempt.json").read_bytes())
    require(base.BUILD.fullmatch(row["build"]))
    base.utc(row["started_at"])
    case = order[number - 1]
    require(
        row
        == dict(
            run_id=stamp,
            number=number,
            case=case,
            scenario="takeback-" + case,
            started_at=row["started_at"],
            build=row["build"],
        )
    )
    log_failure(work, row, "interrupted")
    return 0


def run(work, stamp, number):
    from eval import run_core_scene as scene

    order = cases()
    require(STAMP.fullmatch(stamp) and 1 <= number <= len(order))
    case = order[number - 1]
    folder = work / "public" / stamp
    folder.parent.mkdir(exist_ok=True)
    marker = work / "attempt.json"
    if folder.exists() or folder.is_symlink() or marker.exists():
        return 2
    try:
        build = scene.installed_release()
        picture, background = scene.assets(work)
        api = create_workshop(scene, picture.host, build)
    except TimeoutError:
        print("Workshop unavailable within 10 minutes. No visit started.", file=sys.stderr)
        return 3
    except Exception:
        print("Could not create a workshop. No visit started.", file=sys.stderr)
        return 3
    attempt = dict(
        build=build,
        run_id=stamp,
        number=number,
        case=case,
        scenario="takeback-" + case,
        started_at=datetime.now(UTC).isoformat(),
    )
    start = work / "attempt.tmp"
    start.write_text(json.dumps(attempt))
    start.rename(marker)
    try:
        return visit(scene, work, attempt, api, picture, background)
    except Halt as error:
        reason = str(error)
    except Missed:
        reason = "case-not-reached"
    except TimeoutError:
        reason = "timeout"
    except Exception:
        reason = "visit-failed"
    log_failure(work, attempt, reason)
    return 2 if reason in STOP else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", nargs="?", type=Path, const=DEFAULT)
    mode.add_argument("--summary", action="store_true")
    mode.add_argument("action", nargs="?", choices=["run", "recover"])
    parser.add_argument("work", nargs="?", type=Path)
    parser.add_argument("stamp", nargs="?")
    parser.add_argument("number", nargs="?", type=int)
    args = parser.parse_args()
    if args.action:
        if args.number is None:
            parser.error("need work, stamp and number")
        if args.action == "recover":
            return recover(args.work, args.stamp, args.number)
        return run(args.work, args.stamp, args.number)
    return report(args.check or DEFAULT, args.summary)


if __name__ == "__main__":
    raise SystemExit(main())
