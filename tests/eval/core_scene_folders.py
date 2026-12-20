"""Synthetic runs for pytest and the isolated CLI self-test. Never use as live evidence."""

import json
from copy import deepcopy
from datetime import UTC, datetime
from hashlib import sha256

import verify_evidence as base
from services.evidence.run_folder import write_run

PAIR = base.ROOT / "evidence/os04/20261218T195350Z/pair.json"
FIXTURES = base.ROOT / "tests/evidence/fixtures"
CASES = {
    "valid": None,
    "earlier-pair": "cut",
    "precise": None,
    "replacement": None,
    "host-fetch": None,
    "missing": "facts",
    "other-helper": "facts",
    "other-sandbox": "facts",
    "unsupported": "facts",
    "incomplete": "facts",
    "late-load": "order",
    "tie": "order",
    "early-fetch": "order",
    "early-card": "order",
    "early-native-denial": "order",
    "late-background": "order",
    "later-load": "order",
    "picture.purging": "cleanup",
    "picture.purged": "cleanup",
    "sandbox.destroyed": "cleanup",
    "origin.deleted": "cleanup",
    "folder.deleted": "cleanup",
    "untimed-delete": "cleanup",
    "changed-node": "cut",
    "stopped": "cut",
    "full-helper": "cut",
    "full-origin": "cut",
    "origin-first": "cut",
    "early-break": "cut",
    "break-before-denial": "cut",
    "no-break-time": "cut",
    "no-closure": "cut",
    "wrong-generation": "cut",
    "closure-only-in-line": "cut",
    "no-submission": "cut",
    "other-loaded-version": "cut",
    "float-sent-version": "cut",
    "float-saved-version": "cut",
    "app-load": "facts",
    "app-cut": "facts",
    "other-submission": "cut",
    "wrong-submission": "cut",
    "short-background": "cut",
    "same-host": "cut",
    "picture-allow": "denial",
    "host-allow": "denial",
    "allow-at-load": "denial",
    "allow-before-load": None,
    "other-allow": None,
    "later-allow": None,
    "rose": "denial",
    "unjoined": "denial",
    "other-operation": "denial",
    "second-closure": "order",
    "closure-at-load": "order",
    "closure-before-load": None,
    "old-closure": "denial",
    "stale-message": "denial",
    "no-message": "denial",
    "second-wordless-denial": "order",
    "doubtful-denial": "denial",
    "other-port": "denial",
    "other-method": "denial",
    "other-program": "denial",
    "unrelated-binding": "denial",
    "wrong-path": "denial",
    "failed-release": "release",
    "other-card": "release",
    "boolean-version": "release",
    "no-control": "control",
    "other-build": "control",
    "pushed": "control",
    "short-control": "control",
    "short-helper": "control",
    "no-helper-counts": "control",
    "other-picture": "control",
    "no-attempts": "folder",
    "missing-current": "folder",
    "failed-current": "attempts",
    "tampered": "folder",
}


def refusal(sandbox, host, summary, revision, stamp):
    decision = json.loads((FIXTURES / "gateway/decisions.jsonl").read_bytes())
    request = json.loads((FIXTURES / "gateway/gateway-ocsf.jsonl").read_bytes())
    gateway = dict(
        layer="gateway",
        event="request",
        source="gateway-ocsf.jsonl:1",
        time_ms=stamp + 1,
        request_id=request["metadata"]["correlation_uid"],
        status=request["status"],
        status_detail=request["status_detail"],
        operation=request["api"]["operation"],
    )
    decision.update(
        layer="guard",
        event="deny",
        source="decisions.jsonl:1",
        time_ms=stamp,
        time=datetime.fromtimestamp(stamp / 1000, UTC).isoformat(),
        matched_rule_id=f"p-{revision}",
        ledger_revision=revision,
        joined=True,
        gateway_status=gateway["status"],
        gateway_ocsf_source=gateway["source"],
        request_id=gateway["request_id"],
        gateway_source="gateway.log:1",
        join_rule="decision_id",
        gateway_join_rule="correlation_uid",
        refused_by="guard",
    )
    return dict(
        sandbox=sandbox,
        host=host,
        since_ms=stamp - 1,
        guard=decision,
        gateway=gateway,
        bindings=[summary],
        sandbox_missing=True,
        reason="guard omitted sandbox",
    )


def plant(folder, case="valid"):
    """Rebuild the chain and manifest so each planted defect reaches its own check."""
    inputs = {k: sha256((base.ROOT / k).read_bytes()).hexdigest() for k in base.INPUTS}
    seed = folder.with_name(folder.name + "-seed")
    base.example(seed, inputs, "valid")
    run, ledger, data = base.read_folder(seed)
    receipt = base.loads(data["receipt.json"])
    row = receipt["rows"][0]
    old, new = row["old_version_id"], row["replacement_version_id"]
    revision = row["withdrawal_revision"]
    source = (
        base.ROOT / "evidence/os04/20261218T194134Z/pair.json" if case == "earlier-pair" else PAIR
    )
    pair = base.loads(source.read_bytes())
    push, withheld = pair["push"], pair["withhold"]
    helper, sandbox = push["helper_id"], push["sandbox"]
    cut = push["cut"]["evidence"]
    host, size = cut["host"], cut["size"]
    # Synthetic helper measurements. OS04 only saved origin counts for the picture.
    control = dict(
        name="cut-pair",
        observed=True,
        expected=True,
        passed=True,
        evidence=pair,
        build=run["build"],
        helper_bytes=dict(push=size // 4, withhold=size),
    )
    job = base.loads((FIXTURES / "job.json").read_bytes())
    job.update(
        layer="app",
        event="job",
        source="job.json",
        time_ms=None,
        helper_id=helper,
        job_id=push["job_id"],
    )
    other = job | dict(job_id=withheld["job_id"], helper_id=withheld["helper_id"])
    summary = dict(
        layer="app",
        event="ledger",
        source="summary.json",
        time_ms=None,
        sandbox=sandbox,
        job_id=job["job_id"],
        ledger_version=old,
        errors=[],
    )
    load = cut["load"]
    start = load["time_ms"]
    # The saved pairs are older than this counter.
    for counts in (push["picture_before"], cut["before"], push["picture_after"], cut["after"]):
        counts["closed_ms"] = 0
    push["picture_after"]["closed_ms"] = cut["after"]["closed_ms"] = cut["deny"]["time_ms"] + 2
    saved = int(push["background_fetch"]["ended"] * 1000) + 1
    deny = dict(
        layer="openshell_network",
        event="deny",
        message=f"Transparent TCP denied before relay: endpoint {host}:443 is not allowed",
        source="sandbox-logs.txt:1",
        origin="sandbox",
        host=host,
        time_ms=saved + 1,
        port=443,
        process="/usr/local/libexec/say-uncheese/card-worker",
        pid=177,
    )
    fetch = dict(
        helper_id=helper,
        host=host,
        path=job["picture_path"],
        load=load,
        deny=deny,
        before=cut["before"],
        after=deepcopy(cut["after"]),
    )
    grant = refusal(sandbox, host, summary, revision, saved + 2)

    def event(name, time_ms, **fields):
        return dict(
            layer="broker",
            event=name,
            source="events.jsonl",
            revision=revision,
            time_ms=time_ms,
            workshop="fixture",
            asset=job["asset_sha256"],
            **fields,
        )

    commit = event("takeback.committed", start - 2, bindings={helper: sandbox})
    loaded = event("policy.loaded", start + 1, helper=helper)
    loaded["policy_version"] = push["pushed_version"]
    if sent := push["push_output"].get("submitted"):  # The earlier pair did not save it.
        loaded["submitted"] = list(sent)
    download = event("download.cut", saved, helper=helper, evidence=cut)
    denied = event("fetch.denied", saved + 4, helper=helper, evidence=fetch)
    refused = event("regrant.refused", saved + 5, helper=helper, evidence=grant)
    card = event(
        "card.rebuilt",
        saved + 6,
        helper=helper,
        evidence=dict(states={old: "rebuilt"}, already_sent=[]),
    )
    cleanup = event("picture.purged", saved + 9)
    # The broker and ledger use different streams. Deliberately shuffle broker rows.
    records = [
        *ledger[1:],
        job,
        other,
        summary,
        commit,
        load,
        loaded,
        cleanup,
        card,
        denied,
        download,
        refused,
    ]
    attempt = base.loads(data["attempts.jsonl"]) | {"run_id": folder.name}
    attempts = [attempt | dict(run_id="prior", outcome="fail"), attempt]

    if case == "precise":
        refused["time_ms"] = denied["time_ms"]
        for index, item in enumerate((denied, refused)):
            stamp = datetime.fromtimestamp(item["time_ms"] / 1000, UTC)
            item["time"] = stamp.replace(microsecond=stamp.microsecond + index).isoformat()
    elif case in ("replacement", "boolean-version"):
        summary["errors"] = ["no card"]
        card.update(
            event="card.replacement_verified",
            evidence=dict(
                failed_originals=[True if case == "boolean-version" else old],
                verified_replacements=[new],
            ),
        )
    elif case == "missing":
        records.remove(refused)
    elif case == "other-helper":
        card["helper"] = "another"
    elif case == "other-sandbox":
        grant["sandbox"] = "another"
    elif case == "unsupported":
        denied["unsupported"] = True
    elif case == "late-load":
        loaded["time_ms"] = saved + 1
    elif case == "tie":
        refused["time_ms"] = card["time_ms"]
    elif case == "early-fetch":
        denied["time_ms"] = saved - 1
    elif case == "early-card":
        card["time_ms"] = saved + 3
    elif case == "early-native-denial":
        deny["time_ms"] = start
    elif case == "late-background":
        push["background_fetch"]["ended"] += 1
    elif case == "later-load":
        records.append(load | dict(helper_id=helper, time_ms=saved, sandbox_time_ms=saved))
    elif case in (
        "picture.purging",
        "picture.purged",
        "sandbox.destroyed",
        "origin.deleted",
        "folder.deleted",
    ):
        cleanup.update(event=case, time_ms=saved + 5)
    elif case == "untimed-delete":
        cleanup["time_ms"] = None
    elif case == "changed-node":
        push["nodename_after"] = "another"
    elif case == "stopped":
        push["sandbox_phase_after"] = "Stopped"
    elif case == "full-helper":
        control["helper_bytes"]["push"] = size
    elif case == "full-origin":
        cut["after"]["bytes_sent"] = push["picture_after"]["bytes_sent"] = size
    elif case == "origin-first":
        cut["after"]["closed_first"] = push["picture_after"]["closed_first"] = "server"
    elif case == "early-break":
        cut["after"]["closed_ms"] = push["picture_after"]["closed_ms"] = start - 1
    elif case == "break-before-denial":
        cut["deny"] |= dict(time_ms=start + 60, sandbox_time_ms=start + 60)
        cut["after"]["closed_ms"] = push["picture_after"]["closed_ms"] = start + 30
    elif case == "no-break-time":
        del cut["after"]["closed_ms"], push["picture_after"]["closed_ms"]
    elif case == "no-closure":
        del cut["deny"]
    elif case == "wrong-generation":
        cut["deny"]["current_generation"] = cut["deny"]["captured_generation"]
    elif case == "wrong-submission":
        push["push_output"]["submitted"][1] = loaded["submitted"][1] = "bad"
    elif case == "no-submission":
        del push["push_output"]["submitted"], loaded["submitted"]
    elif case == "other-submission":
        loaded["submitted"][1] = "0" * 12
    elif case == "other-loaded-version":
        loaded["policy_version"] += 1
    elif case == "float-sent-version":
        push["push_output"]["submitted"][0] += 0.0
    elif case == "float-saved-version":
        loaded["submitted"][0] += 0.0
    elif case in ("app-load", "app-cut"):
        (loaded if case == "app-load" else download)["layer"] = "app"
    elif case == "short-background":
        push["background_fetch"]["bytes"] -= 1
    elif case == "same-host":
        push["background_fetch"]["url"] = f"https://{host}/b/example"
    elif case == "rose":
        fetch["after"]["requests"] += 1
    elif case in ("allow-at-load", "allow-before-load"):
        early = start if case == "allow-at-load" else start - 2
        records.append(
            deny | dict(event="allow", helper_id=helper, path=fetch["path"], time_ms=early)
        )
    elif case in ("picture-allow", "host-allow", "other-allow", "later-allow"):
        allow = deny | dict(event="allow", helper_id=helper)
        if case == "picture-allow":
            allow["path"] = fetch["path"]
        elif case == "other-allow":
            records.extend([allow | dict(helper_id="other"), allow | dict(host="other")])
            allow["path"] = "/p/other"
        elif case == "later-allow":
            records.append(load | dict(time_ms=saved + 2, sandbox_time_ms=saved + 2))
            allow["time_ms"] = saved + 3
        records.append(allow)
    elif case == "unjoined":
        grant["guard"]["joined"] = False
    elif case == "other-operation":
        grant["gateway"]["request_id"] = "another"
    elif case == "second-wordless-denial":
        row = {k: v for k, v in deny.items() if k != "message"}
        records.append(row | dict(helper_id=helper, time_ms=start + 2, source="x:1"))
    elif case in ("second-closure", "closure-at-load", "closure-before-load"):
        # `start` is the last moment of the load.
        stamp = start + {"second-closure": 2, "closure-at-load": 0, "closure-before-load": -2}[case]
        records.append(
            cut["deny"] | dict(helper_id=helper, time_ms=stamp, sandbox_time_ms=stamp, source="x:1")
        )
    elif case == "old-closure":
        fetch["deny"] = cut["deny"] | {"time_ms": saved + 1, "sandbox_time_ms": saved + 1}
    elif case == "closure-only-in-line":
        cut["deny"] |= dict(message="network decision", sandbox_message=cut["deny"]["message"])
    elif case == "no-message":
        del deny["message"]
    elif case == "stale-message":
        deny["message"] = cut["deny"]["message"]
    elif case in ("host-fetch", "doubtful-denial"):
        deny["unjoined_reason"] = (
            "overlapping_calls" if case == "host-fetch" else "ambiguous_mirror"
        )
    elif case == "other-port":
        deny["port"] = 8091
    elif case == "other-method":
        deny["method"] = "POST"
    elif case == "other-program":
        deny["process"] = "/usr/bin/curl"
    elif case == "unrelated-binding":
        grant["bindings"].append(summary | {"job_id": "different"})
    elif case == "wrong-path":
        fetch["path"] = "/p/other"
    elif case == "failed-release":
        row.update(status="failed", release_check=False)
        receipt.update(K=0, F=1, failed=1)
    elif case == "other-card":
        card["evidence"]["states"] = {new: "rebuilt"}
    elif case == "no-control":
        del pair["withhold"]
    elif case == "other-build":
        control["build"] = "b" * 40
    elif case == "pushed":
        withheld["pushed_version"] = push["pushed_version"]
    elif case == "short-control":
        withheld["picture_after"]["bytes_sent"] -= 1
    elif case == "short-helper":
        control["helper_bytes"]["withhold"] -= 1
    elif case == "no-helper-counts":
        del control["helper_bytes"]
    elif case == "other-picture":
        other["asset_sha256"] = "0" * 64
    elif case == "missing-current":
        attempts.pop()
    elif case == "failed-current":
        attempt["outcome"] = "fail"
    write_run(
        folder,
        build=run["build"],
        scenario=run["scenario"],
        started_at=run["started_at"],
        finished_at=run["finished_at"],
        complete=case != "incomplete",
        records=records,
        receipt=receipt,
        controls=[*base.loads(data["controls.json"]), control],
        attempts=attempts,
        inputs=inputs,
    )
    if case == "no-attempts":
        (folder / "attempts.jsonl").unlink()
    if case == "tampered":
        (folder / "receipt.json").write_bytes(b"{}")
