"""Decide take-back facts from one helper's saved attempt."""

from dataclasses import dataclass

from services.evidence.collector import CONFIG, HTTP, NETWORK, policy_hashes


@dataclass(frozen=True)
class Fact:
    status: str
    evidence: dict


_CLOSES = ("closed_client", "closed_server")
_COUNTS = ("requests", "bytes_sent", "completed", *_CLOSES)
_WRITES = ("UpdateConfig", "ApproveDraftChunk", "ApproveAllDraftChunks")


def _open_count(row):
    return row["requests"] - row["completed"] - row["closed_client"] - row["closed_server"]


def _valid(row):
    return (
        isinstance(row, dict)
        and all(type(row.get(k)) is int and row[k] >= 0 for k in _COUNTS)
        and _open_count(row) >= 0
        and row.get("closed_first") in ("none", "client", "server")
        and (
            row["closed_client"] == row["closed_server"] == 0
            if row["closed_first"] == "none"
            else row["closed_" + row["closed_first"]] > 0
        )
        and (row["requests"] > 0 or row["bytes_sent"] == 0)
    )


def _job(records):
    jobs = [r for r in records if r["layer"] == "app" and r["event"] == "job"]
    return jobs[0] if len(jobs) == 1 else None


def _loads(records, helper_id):
    return [
        r
        for r in records
        if r["layer"] == CONFIG
        and r["event"] == "LOADED"
        and r["origin"] == "sandbox"
        and r.get("helper_id", helper_id) == helper_id
    ]


def _hash_matches(row, digest):
    if not isinstance(digest, str) or not digest.strip() or "unjoined_reason" in row:
        return False
    tags = policy_hashes(row)
    return bool(tags) and all(tag == digest for tag in tags)


def _first(row):
    return min(row["time_ms"], row.get("sandbox_time_ms", row["time_ms"]))


def _last(row):
    return max(row["time_ms"], row.get("sandbox_time_ms", row["time_ms"]))


def _picture(records, helper_id, host, loaded_hash, before, after):
    """Include events that could follow the load. Proof needs stricter ordering."""
    evidence = dict(helper_id=helper_id, host=host, before=before, after=after)
    job = _job(records)
    if not job or not helper_id or job.get("helper_id") != helper_id:
        return evidence | {"reason": "no helper binding"}, []
    if not host:
        return evidence | {"reason": "missing host"}, []
    loads = _loads(records, helper_id)
    hits = [r for r in loads if _hash_matches(r, loaded_hash)]
    if len(hits) != 1:
        return evidence | {
            "reason": "missing or ambiguous policy hash",
            "loaded_hash": loaded_hash,
        }, []
    load = evidence["load"] = hits[0]
    if any(isinstance(r, dict) and not all(k in r for k in _CLOSES) for r in (before, after)):
        return evidence | {"reason": "counters lack close counts"}, []
    if (
        not _valid(before)
        or not _valid(after)
        or any(after[k] < before[k] for k in _COUNTS)
        or before["closed_first"] not in ("none", after["closed_first"])
    ):
        return evidence | {"reason": "invalid origin counters"}, []
    events = [
        r
        for r in records
        if r["layer"] in (NETWORK, HTTP)
        and r["origin"] == "sandbox"
        and host.lower() in (r.get("host"), r.get("sandbox_host"))
        and r.get("helper_id", helper_id) == helper_id
        and _last(r) >= _first(load)
    ]
    return evidence, events


def _closure_message(row):
    return row["layer"] == NETWORK and any(
        isinstance(text, str) and "policy generation is stale" in text
        for text in (row.get("message"), row.get("sandbox_message"))
    )


def _closure(row):
    return row.get("stale") is True or _closure_message(row)


def _stale(row):
    captured = row.get("captured_generation")
    current = row.get("current_generation")
    return (
        row.get("stale") is True
        and _closure_message(row)
        and row.get("origin") == "sandbox"
        and not row.get("process")
        and row.get("pid") is None
        and type(captured) is int
        and type(current) is int
        and current > captured
    )


def _valid_bytes(row, size):
    complete = row["completed"] * size
    unfinished = row["requests"] - row["completed"]
    return complete <= row["bytes_sent"] <= complete + unfinished * (size - 1)


def cut(records, *, helper_id, host, size, loaded_hash, before, after) -> Fact:
    """Require a policy closure and a short transfer at the origin."""
    evidence, events = _picture(records, helper_id, host, loaded_hash, before, after)
    if "reason" in evidence:
        return Fact("not_cut", evidence)
    open_before = _open_count(before)
    client = after["closed_client"] - before["closed_client"]
    server = after["closed_server"] - before["closed_server"]
    evidence.update(
        size=size, open_before=open_before, closed_client_delta=client, closed_server_delta=server
    )
    load = evidence["load"]
    end = min(
        (
            _first(r)
            for r in _loads(records, helper_id)
            if r is not load and _last(r) >= _first(load)
        ),
        default=float("inf"),
    )
    # A later load ends proof of a cut, but a later closure still contradicts idle counters.
    closures = [r for r in events if _closure(r)]
    if open_before:
        closures = [r for r in closures if _first(r) > _last(load) and _last(r) < end]
    deny = closures[0] if closures else None
    if len(closures) == 1:
        evidence["deny"] = deny
    elif closures:
        evidence["closures"] = closures
    if (
        type(size) is not int
        or size <= 0
        or before["requests"] != after["requests"]
        or not _valid_bytes(before, size)
        or not _valid_bytes(after, size)
    ):
        reason = "inconsistent size or counters"
    elif open_before > 1:
        reason = "ordering unproven for more than one open download"
    elif open_before == 0:
        for row in records:
            if row["event"] == "gap" and row["source"].partition(":")[0] == "sandbox-logs.txt":
                return Fact("not_cut", evidence | {"gap": row, "reason": "sandbox log gap"})
        if deny:
            reason = "closure conflicts with idle counters"
        elif before != after:
            reason = "idle counters changed"
        else:
            return Fact("none_open", evidence)
    elif (
        len(closures) != 1
        or deny["event"] != "deny"
        or not _stale(deny)
        or "unjoined_reason" in deny
    ):
        reason = "no clear stale generation denial under this policy"
    elif before["closed_first"] != "none":
        reason = "origin already recorded an earlier closure"
    elif after["completed"] != before["completed"]:
        reason = "a download completed"
    elif server:
        reason = "the origin closed a download"
    elif client != 1:
        reason = "a download is still open"
    else:
        return Fact("cut", evidence)
    return Fact("not_cut", evidence | {"reason": reason})


def fetch(records, *, helper_id, host, path, loaded_hash, before, after) -> Fact:
    """A stale tunnel closure describes the old request, not a new fetch."""
    evidence, events = _picture(records, helper_id, host, loaded_hash, before, after)
    evidence["path"] = path
    if "reason" in evidence:
        return Fact("could_not_check", evidence)
    for row in events:
        # Even an unproven closure is not evidence of a new fetch.
        if _first(row) <= _last(evidence["load"]) or row.get("path", path) != path or _closure(row):
            continue
        if str(row.get("unjoined_reason", "")).startswith("mirror conflict:"):
            return Fact("could_not_check", evidence | {"reason": row["unjoined_reason"]})
        if row["event"] == "allow":
            return Fact(
                "not_denied", evidence | {"allow": row, "reason": "OpenShell allowed access"}
            )
        if row["event"] == "deny" and "unjoined_reason" not in row:
            evidence["deny"] = row
    if after["requests"] > before["requests"]:
        return Fact("not_denied", evidence | {"reason": "origin requests increased"})
    if "deny" in evidence:
        return Fact("denied", evidence)
    return Fact("could_not_check", evidence | {"reason": "no matching fetch after load"})


def _refusal(records, guard):
    if not (
        guard.get("joined") is True
        and guard.get("gateway_status") == "Failure"
        and guard.get("request_id")
        and guard.get("gateway_ocsf_source")
    ):
        return None
    return next(
        (
            r
            for r in records
            if r["layer"] == "gateway"
            and r["event"] == "request"
            and r["source"] == guard["gateway_ocsf_source"]
            and r["request_id"] == guard["request_id"]
            and r["time_ms"] >= guard["time_ms"]
            and r["status"] == "Failure"
            and r.get("operation") == guard["method"]
            and r.get("status_detail") == "rejected:permission_denied"
        ),
        None,
    )


def _allowed(records, job, evidence):
    """Require picture reads on the trusted host before the write and after the load."""
    guard = evidence["guard"]
    if guard.get("gateway_status", "Success") != "Success":
        return Fact("could_not_check", evidence | {"reason": "gateway did not apply the write"})
    if not job or not job.get("helper_id"):
        return Fact("could_not_check", evidence | {"reason": "missing picture job"})
    loads = [r for r in _loads(records, job.get("helper_id")) if _first(r) > guard["time_ms"]]
    if not loads:
        return Fact("could_not_check", evidence | {"reason": "no load after guard allow"})
    load = evidence["load"] = loads[0]
    gets = [
        r
        for r in records
        if r["layer"] == HTTP
        and r["origin"] == "sandbox"
        and r["event"] == "allow"
        and r["method"] == "GET"
        and r["path"] == job["picture_path"]
        and r["host"] == evidence["host"].lower()
        and r.get("helper_id", job["helper_id"]) == job["helper_id"]
        and "unjoined_reason" not in r
    ]
    earlier = next((r for r in gets if _last(r) < guard["time_ms"]), None)
    later = next((r for r in gets if _first(r) > _last(load)), None)
    if earlier and later and len(loads) == 1 and "unjoined_reason" not in load:
        evidence.update(job=job, previous=earlier, allow=later)
        return Fact("allowed", evidence)
    return Fact("could_not_check", evidence | {"reason": "load does not prove a picture grant"})


def _bound(row, job, sandbox):
    if row["sandbox"] != sandbox:
        return False
    if row["event"] == "ledger":
        return job is not None and row.get("job_id") == job["job_id"]
    return not job or row.get("picture_path") == job["picture_path"]


def regrant(records, *, sandbox, host, since_ms) -> Fact:
    """Decisions without a sandbox need the broker's own binding for this attempt."""
    job = _job(records)
    evidence = {"sandbox": sandbox, "host": host, "since_ms": since_ms}
    attempts = [
        r
        for r in records
        if r["layer"] == "guard"
        and r["event"] in ("allow", "deny")
        and r.get("method") in _WRITES
        and r["time_ms"] > since_ms
        and r.get("sandbox", sandbox) == sandbox
    ]
    if not sandbox or not attempts:
        return Fact("could_not_check", evidence | {"reason": "no policy write for this sandbox"})
    if any("sandbox" not in r for r in attempts):
        bindings = [
            r
            for r in records
            if "sandbox" in r
            and (r["layer"], r["event"]) in (("approver", "start"), ("app", "ledger"))
        ]
        evidence.update(bindings=bindings, sandbox_missing=True, reason="guard omitted sandbox")
        if not bindings or not all(_bound(r, job, sandbox) for r in bindings):
            return Fact("could_not_check", evidence | {"attempts": attempts})
    # An allow cannot be erased by a separate refused write.
    for guard in attempts:
        if guard["event"] == "allow":
            return _allowed(records, job, evidence | {"guard": guard})
    for guard in attempts:
        if request := _refusal(records, guard):
            return Fact("refused", evidence | {"guard": guard, "gateway": request})
    return Fact(
        "could_not_check",
        evidence | {"attempts": attempts, "reason": "missing joined gateway refusal for sandbox"},
    )


def rebuild(states: dict[int, str]) -> Fact:
    """A card that was already sent cannot be rebuilt."""
    if not isinstance(states, dict) or any(
        type(version) is not int or type(state) is not str for version, state in states.items()
    ):
        return Fact("not_rebuilt", {"reason": "unreadable states"})
    sent = sorted(version for version, state in states.items() if state == "already sent")
    evidence = {"states": dict(states), "already_sent": sent}
    if not states:
        return Fact("not_rebuilt", evidence | {"reason": "no cards"})
    if len(sent) == len(states):
        return Fact("none_unsent", evidence)
    if any(s not in ("rebuilt", "already sent") for s in states.values()):
        return Fact("not_rebuilt", evidence | {"reason": "unsent card not rebuilt"})
    return Fact("rebuilt", evidence)
