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
    "full-path": None,
    "inside-folder": None,
    "no-call": "started",
    "two-calls": "started",
    "read-only-call": "started",
    "other-job-command": "started",
    "longer-command": "started",
    "inside-no-folder": "started",
    "other-folder": "started",
    "words-in-call-id": "started",
    "not-cut-answer": "started",
    "other-helper-call": "started",
    "unlinked-request": "started",
    "unlinked-connection": "started",
    "request-of-another-call": "started",
    "connection-of-another-program": "started",
    "request-after-take-back": "started",
    "request-before-call": "started",
    "call-ended-before-cut": "started",
    "call-ended-before-log-copy": None,
    "call-not-linked": "started",
    "call-without-partners": "started",
    "call-without-answer-source": "started",
    "connection-of-another-helper": "started",
    "request-of-another-helper": "started",
    "connection-to-another-port": "started",
    "request-to-another-port": "started",
    "request-in-doubt": "started",
    "call-in-doubt": "started",
    "connection-seen-for-another-host": "started",
    "relative-path-inside-folder": "started",
    "connection-copied-after-take-back": "started",
    "request-before-connection": "started",
    "connection-from-another-record": "started",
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

    call = dict(
        layer="agent",
        event="call",
        source="transcript.jsonl:7",
        time_ms=start - 20,
        end_ms=cut["deny"]["sandbox_time_ms"] + 9,
        helper_id=helper,
        joined=True,
        partners=[
            "ocsf-events.json:3",
            "sandbox-logs.txt:5",
            "ocsf-events.json:4",
            "sandbox-logs.txt:6",
        ],
        tool="exec",
        tool_call_id="call_fixture",
        command=f"cd skills/make-card && python3 make_card.py --job {job['job_id']}"
        f" --recipe {job['recipe_id']}",
        exit_code=8,
        result="CUT\n\n(Command exited with code 8)",
        result_source="transcript.jsonl:8",
    )
    opened = dict(
        layer="openshell_network",
        event="allow",
        message=f"CONNECT_L7 allowed {host}:443",
        source="ocsf-events.json:3",
        origin="sandbox",
        host=host,
        time_ms=start - 9,
        sandbox_source="sandbox-logs.txt:5",
        sandbox_time_ms=start - 9,
        port=443,
        process="/usr/local/libexec/say-uncheese/card-worker",
        pid=170,
        joined=True,
        join_rule="unique_window",
        tool_call_id=call["tool_call_id"],
        call_source=call["source"],
    )
    asked = {k: v for k, v in opened.items() if k not in ("process", "pid")} | dict(
        layer="openshell_http",
        message=f"L7_REQUEST allow GET {host}:443{job['picture_path']} reason=",
        source="ocsf-events.json:4",
        time_ms=start - 8,
        sandbox_source="sandbox-logs.txt:6",
        sandbox_time_ms=start - 7,
        method="GET",
        path=job["picture_path"],
        join_rule="window_no_process",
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
        call,
        opened,
        asked,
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
    elif case == "full-path":
        home = "/sandbox/workspace/.openclaw/sandbox-skills/"
        call["command"] = call["command"].replace("cd skills/make-card && python3 ", "python3 -B ")
        call["command"] = call["command"].replace("make_card", home + "skills/make-card/make_card")
    elif case in ("inside-folder", "inside-no-folder"):
        call["command"] = call["command"].removeprefix("cd skills/make-card && ")
        if case == "inside-folder":
            call["workdir"] = "/sandbox/workspace/.openclaw/sandbox-skills/skills/make-card"
    elif case == "other-folder":
        call["workdir"] = "/sandbox/words of a helper"
    elif case == "words-in-call-id":
        call["tool_call_id"] = opened["tool_call_id"] = asked["tool_call_id"] = "words of a helper"
    elif case == "no-call":
        records.remove(call)
    elif case == "two-calls":
        records.append(call | dict(source="transcript.jsonl:9"))
    elif case == "read-only-call":
        call["tool"] = "read"
    elif case == "other-job-command":
        call["command"] = call["command"].replace(job["job_id"], "another")
    elif case == "longer-command":
        call["command"] += " && uname -n"
    elif case == "not-cut-answer":
        call.update(exit_code=0, result="CARD_READY")
    elif case == "other-helper-call":
        call["helper_id"] = "another"
    elif case in ("unlinked-request", "unlinked-connection"):
        line = asked if case == "unlinked-request" else opened
        line.update(joined=False, unjoined_reason="overlapping_calls")
        for key in ("join_rule", "tool_call_id", "call_source"):
            del line[key]
    elif case == "request-of-another-call":
        asked["tool_call_id"] = "call_other"
    elif case == "connection-of-another-program":
        opened["process"] = "/usr/bin/curl"
    elif case == "request-after-take-back":
        asked["time_ms"] = asked["sandbox_time_ms"] = start - 2
    elif case == "request-before-call":
        for line in (opened, asked):
            line["time_ms"] = line["sandbox_time_ms"] = call["time_ms"] - 1
    elif case == "call-ended-before-cut":
        call["end_ms"] = cut["deny"]["time_ms"] - 1
    elif case == "call-ended-before-log-copy":
        assert cut["deny"]["sandbox_time_ms"] > cut["deny"]["time_ms"]
        call["end_ms"] = cut["deny"]["time_ms"]
    elif case == "call-not-linked":
        call["joined"] = False
    elif case == "call-without-partners":
        call["partners"] = call["partners"][:2]
    elif case == "call-without-answer-source":
        del call["result_source"]
    elif case in ("connection-of-another-helper", "request-of-another-helper"):
        (opened if case.startswith("connection") else asked)["helper_id"] = "helper-9"
    elif case in ("connection-to-another-port", "request-to-another-port"):
        (opened if case.startswith("connection") else asked)["port"] = 80
    elif case == "call-in-doubt":
        call["unjoined_reason"] = "missing_or_ambiguous_partner"
    elif case == "connection-seen-for-another-host":
        opened["sandbox_host"] = "other.example"
    elif case == "relative-path-inside-folder":
        call["workdir"] = "/sandbox/workspace/.openclaw/sandbox-skills/skills/make-card"
        assert "cd skills/make-card &&" in call["command"]
    elif case == "request-in-doubt":
        asked["unjoined_reason"] = "overlapping_calls"
    elif case == "connection-copied-after-take-back":
        opened["sandbox_time_ms"] = start - 2
    elif case == "request-before-connection":
        asked["time_ms"] = asked["sandbox_time_ms"] = opened["time_ms"] - 1
    elif case == "connection-from-another-record":
        opened["call_source"] = "transcript.jsonl:1"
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
