"""Decide take-back facts from one helper's saved attempt."""

from dataclasses import dataclass

from services.evidence.collector import CONFIG, HTTP, LATE_MS, NETWORK, WORKER, policy_hashes
from services.ledger.withdrawn_rules import dns_name


@dataclass(frozen=True)
class Fact:
    status: str
    evidence: dict


_CLOSES = ("closed_client", "closed_server")
_COUNTS = ("requests", "bytes_sent", "completed", *_CLOSES)
_WRITES = ("UpdateConfig", "ApproveDraftChunk", "ApproveAllDraftChunks")


# Every picture host is served on this port. Another port is another service.
_PORT = 443


def open_count(row):
    return row["requests"] - row["completed"] - row["closed_client"] - row["closed_server"]


def _valid(row):
    return (
        isinstance(row, dict)
        and all(type(row.get(k)) is int and row[k] >= 0 for k in _COUNTS)
        and open_count(row) >= 0
        and row.get("closed_first") in ("none", "client", "server")
        and (
            row["closed_client"] == row["closed_server"] == 0
            if row["closed_first"] == "none"
            else row["closed_" + row["closed_first"]] > 0
        )
        and (row["requests"] > 0 or row["bytes_sent"] == 0)
    )


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _timestamp(value):
    return type(value) is int and -(2**63) <= value < 2**63


def _record_valid(row):
    """Only gaps, snapshots and diagnostics can lack a clock."""
    if not isinstance(row, dict) or not all(
        _text(row.get(k)) for k in ("layer", "event", "source")
    ):
        return False
    layer, event = row["layer"], row["event"]
    if "unjoined_reason" in row and not _text(row["unjoined_reason"]):
        return False
    if "sandbox_time_ms" in row:
        mirror = row["sandbox_time_ms"]
        if (
            not _timestamp(mirror)
            or not _timestamp(row.get("time_ms"))
            or not 0 <= mirror - row["time_ms"] <= LATE_MS
        ):
            return False
    if not _timestamp(row.get("time_ms")):
        untimed = (
            event == "gap"
            or layer in ("app", "origin")
            or (layer, event) == ("guard", "diagnostic")
        )
        if not untimed or "time_ms" not in row or row["time_ms"] is not None:
            return False
    if layer == "app" and event == "job":
        return _text(row.get("job_id")) and _text(row.get("picture_path"))
    if layer == "gateway" and event == "request":
        return _text(row.get("status")) and _text(row.get("request_id"))
    if layer not in (NETWORK, HTTP, CONFIG):
        return True
    if row.get("origin") not in ("sandbox", "gateway"):
        return False
    if any(
        k in row and not _text(row[k]) for k in ("helper_id", "sandbox_host", "policy_hash", "hash")
    ):
        return False
    if any(
        row.get(k) is not None and not isinstance(row[k], str)
        for k in ("message", "sandbox_message", "process")
    ):
        return False
    if layer == CONFIG:
        hashes = policy_hashes(row)
        return all(_text(tag) and tag == hashes[0] for tag in hashes)
    port = row.get("port")
    if port is not None and (type(port) is not int or not 0 < port <= 65535):
        return False
    if not _text(row.get("host")) or event not in ("allow", "deny"):
        return False
    if layer == HTTP:
        return _text(row.get("method")) and _text(row.get("path"))
    if row.get("pid") is not None and type(row["pid"]) is not int:
        return False
    return type(row.get("stale", False)) is bool and all(
        k not in row or (type(row[k]) is int and row[k] >= 0)
        for k in ("captured_generation", "current_generation")
    )


def _valid_records(records):
    return isinstance(records, list) and all(_record_valid(r) for r in records)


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


def latest_load_ms(records, helper_id) -> int | None:
    """The sandbox-clock time of the newest policy load in `records`, or None.

    Read this before the push. The withdrawal's load is the one strictly after it, on the
    same clock, so no host-to-sandbox clock skew enters the comparison.
    """
    if not _valid_records(records):
        return None
    times = [_last(r) for r in _loads(records, helper_id)]
    return max(times) if times else None


def _next_load(records, helper_id, load):
    """When the selected load stopped being the policy in force."""
    return min(
        (
            _first(r)
            for r in _loads(records, helper_id)
            if r is not load and _last(r) >= _first(load)
        ),
        default=float("inf"),
    )


def _clearly_over(records, helper_id, load):
    """The last moment at which the selected load could still be the policy in force."""
    return min(
        (
            _last(r)
            for r in _loads(records, helper_id)
            if _first(r) > _last(load) and "unjoined_reason" not in r
        ),
        default=float("inf"),
    )


def _names(value, host):
    """Whether `value` is this host, or None when the two names cannot be compared."""
    if not value:
        return False
    try:
        return dns_name(value) == dns_name(host)
    except ValueError:
        return None


def _picture(records, helper_id, host, loaded_hash, prior_load_ms, before, after, unchanged=False):
    """Include events that could follow the load. Proof needs stricter ordering.

    The withdrawn policy can equal the helper's starting policy, so its hash can appear
    on the first load too. Only a load strictly after `prior_load_ms` (from
    `latest_load_ms` read before the push, on the sandbox's clock) can be the
    withdrawal's load, and it must be the only such load with the hash.

    `unchanged` means OpenShell answered that the sandbox already had the pushed policy,
    so no load follows the push. Then the policy in force is the newest load, which must
    carry the hash and come no later than `prior_load_ms`. Only events that may come
    after `prior_load_ms` are included, so nothing from before the take-back is read as
    an answer to it.
    """
    evidence = dict(helper_id=helper_id, host=host, before=before, after=after)
    if not _timestamp(prior_load_ms) or prior_load_ms < 0:
        return evidence | {"reason": "invalid prior load time"}, []
    if not _valid_records(records):
        return evidence | {"reason": "invalid evidence records"}, []
    job = _job(records)
    if not job or not _text(helper_id) or job.get("helper_id") != helper_id:
        return evidence | {"reason": "no helper binding"}, []
    if not _text(host):
        return evidence | {"reason": "missing host"}, []
    loads = _loads(records, helper_id)
    if unchanged is True:
        in_force = [r for r in loads if _next_load(records, helper_id, r) == float("inf")]
        if (
            len(in_force) != 1
            or not _hash_matches(in_force[0], loaded_hash)
            or _last(in_force[0]) > prior_load_ms
        ):
            return evidence | {
                "reason": "the kept policy is not the policy in force",
                "loaded_hash": loaded_hash,
            }, []
        load = evidence["load"] = in_force[0]
        evidence["unchanged"] = True
    elif unchanged is not False:
        return evidence | {"reason": "invalid unchanged flag"}, []
    else:
        hits = [r for r in loads if _hash_matches(r, loaded_hash) and _first(r) > prior_load_ms]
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
    events = []
    for r in records:
        if (
            r["layer"] in (NETWORK, HTTP)
            and r["origin"] == "sandbox"
            and r.get("helper_id", helper_id) == helper_id
            and (_last(r) > prior_load_ms if unchanged else _last(r) >= _first(load))
        ):
            named = [_names(r.get(key), host) for key in ("host", "sandbox_host")]
            if None in named:
                # It may be the picture's host, so it proves nothing and rules nothing out.
                return evidence | {"reason": "a host name cannot be compared", "event": r}, []
            if any(named):
                events.append(r)
    return evidence, events


def _closure_message(row):
    return row["layer"] == NETWORK and any(
        isinstance(text, str) and "policy generation is stale" in text
        for text in (row.get("message"), row.get("sandbox_message"))
    )


def _closure(row):
    return (
        row.get("stale") is True
        or "captured_generation" in row
        or "current_generation" in row
        or _closure_message(row)
    )


def _wordless(row):
    """A denial whose record has no message. It could be a closure or a fresh refusal."""
    return row["event"] == "deny" and not _text(row.get("message"))


def _stale(row):
    captured = row.get("captured_generation")
    current = row.get("current_generation")
    return (
        row.get("stale") is True
        and _closure_message(row)
        and row.get("origin") == "sandbox"
        and row.get("port") == _PORT
        and not row.get("process")
        and row.get("pid") is None
        and type(captured) is int
        and type(current) is int
        and current > captured
    )


# The line was read. Only the tool call that caused it is unknown.
_NO_CALL = ("overlapping_calls", "mirror_outside_window")


def _unread(row):
    """A sandbox log line that nobody could read, so it could hide a transfer.

    A routine line cannot describe a transfer. The two join gaps name a line that was read
    and kept as its own record; only its tool call is unknown. A duplicate repeats a line
    that was kept.
    """
    return (
        row["event"] == "gap"
        and row["source"].partition(":")[0] == "sandbox-logs.txt"
        and row.get("routine") is not True
        and row["gap"] not in (*_NO_CALL, "duplicate_log")
    )


def _log_gap(records, host):
    """The first unread sandbox line. No verdict is confirmed beside one.

    A line that could belong to two connections was read. It cannot hide the picture if the
    line and both connections name one other host. The card worker opens its intake
    connection twice within milliseconds, so this happens in ordinary runs.
    """
    gap = next(
        (r for r in records if _unread(r) and _names(r.get("only_host", host), host) is not False),
        None,
    )
    return gap and {"gap": gap, "reason": "sandbox log gap"}


def _valid_bytes(row, size):
    complete = row["completed"] * size
    unfinished = row["requests"] - row["completed"]
    return complete <= row["bytes_sent"] <= complete + unfinished * (size - 1)


def cut(
    records, *, helper_id, host, size, loaded_hash, prior_load_ms, before, after, unchanged=False
) -> Fact:
    """Require a policy closure and a short transfer at the origin.

    A kept policy (`unchanged`) loaded before the take-back, so it can show that nothing
    was open, never that this take-back cut a download.
    """
    evidence, events = _picture(
        records, helper_id, host, loaded_hash, prior_load_ms, before, after, unchanged
    )
    if "reason" in evidence:
        return Fact("not_cut", evidence)
    open_before = open_count(before)
    client = after["closed_client"] - before["closed_client"]
    server = after["closed_server"] - before["closed_server"]
    evidence.update(
        size=size, open_before=open_before, closed_client_delta=client, closed_server_delta=server
    )
    load = evidence["load"]
    end = _next_load(records, helper_id, load)
    # A later load ends proof of a cut, but a later closure still contradicts idle counters.
    # A denial without its words could be a closure, so it counts too.
    closures = [r for r in events if _closure(r) or _wordless(r)]
    if open_before:
        over = _clearly_over(records, helper_id, load)
        closures = [r for r in closures if _first(r) <= over]
    deny = closures[0] if closures else None
    gap = _log_gap(records, host)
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
    elif unchanged and open_before:
        reason = "a download was open, and no new policy loaded"
    elif open_before > 1:
        reason = "ordering unproven for more than one open download"
    elif open_before == 0:
        if gap:
            return Fact("not_cut", evidence | gap)
        if deny:
            reason = "closure conflicts with idle counters"
        elif before != after:
            reason = "idle counters changed"
        else:
            return Fact("none_open", evidence)
    elif (
        len(closures) != 1
        or not _last(load) < _first(deny) <= _last(deny) < end  # Clearly under this policy.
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
    elif type(after.get("closed_ms")) is not int or after["closed_ms"] <= _last(load):
        # It ended by itself. The stale denial was about another connection of this helper.
        reason = "the download did not end under the new policy"
    elif after["closed_ms"] < _first(deny):
        # OpenShell names the stale tunnel first and then closes it.
        reason = "the download ended before the denial"
    elif gap:
        return Fact("not_cut", evidence | gap)
    else:
        return Fact("cut", evidence)
    return Fact("not_cut", evidence | {"reason": reason})


def fetch(
    records,
    *,
    helper_id,
    host,
    path,
    loaded_hash,
    prior_load_ms,
    before,
    after,
    unchanged=False,
    answer_after_ms=None,
) -> Fact:
    """A stale tunnel closure describes the old request, not a new fetch.

    The host starts this fetch itself, so no tool call of the helper has to match it.
    Under a kept policy (`unchanged`) the take-back starts at `prior_load_ms`, not at the
    load, so only a denial clearly after that time answers this fetch. `answer_after_ms`
    is the newest time already in the logs just before the host's fetch: a denial at or
    before it cannot answer that fetch. An allow or an unclear row after `prior_load_ms`
    still counts, wherever it falls.
    """
    evidence, events = _picture(
        records, helper_id, host, loaded_hash, prior_load_ms, before, after, unchanged
    )
    evidence["path"] = path
    if "reason" in evidence:
        return Fact("could_not_check", evidence)
    if not _text(path):
        return Fact("could_not_check", evidence | {"reason": "invalid picture path"})
    if answer_after_ms is not None:
        if (
            not evidence.get("unchanged")
            or not _timestamp(answer_after_ms)
            or answer_after_ms < prior_load_ms
        ):
            return Fact("could_not_check", evidence | {"reason": "invalid answer bound"})
        evidence["answer_after_ms"] = answer_after_ms
    end = _next_load(records, helper_id, evidence["load"])
    start = prior_load_ms if evidence.get("unchanged") else _last(evidence["load"])
    unclear = None
    connections = []
    decisions = []
    denies = []
    for row in events:
        # Even an unproven closure is not evidence of a new fetch.
        if row["event"] == "deny" and _closure(row):
            continue
        if row["layer"] == HTTP and row.get("port") == _PORT:
            decisions.append(row)
        if row.get("path", path) != path and not (
            row["event"] == "allow" and row["path"] == path + "/"
        ):
            continue
        if _first(row) <= start:
            # Nobody can say whether it came before or after the load (or the take-back).
            # A denial that was read without doubt gave nothing away in either case.
            if row["event"] != "deny" or row.get("unjoined_reason", _NO_CALL[0]) not in _NO_CALL:
                unclear = unclear or row
            continue
        if row.get("unjoined_reason", "").startswith("mirror conflict:"):
            return Fact("could_not_check", evidence | {"reason": row["unjoined_reason"]})
        if row["event"] == "allow":
            if (
                row["layer"] == NETWORK
                and row.get("policy_name") == "picture"
                and row.get("port") == _PORT
                and row.get("process") == WORKER
                and row.get("inspected", True)
                and not row.get("carries_request")
            ):
                connections.append(row)
                continue
            return Fact(
                "not_denied", evidence | {"allow": row, "reason": "OpenShell allowed access"}
            )
        # A denial under a later policy says nothing about the withdrawal's load.
        if (
            row["event"] == "deny"
            and not _wordless(row)
            and row.get("port") == _PORT
            # A refused tunnel names no method. The proxy saw only the host and the port.
            and row.get("method") in (None, "GET")
            # Another program's refusal does not show that the card worker was refused.
            and row.get("process") in (None, "", WORKER)
            and row.get("unjoined_reason", _NO_CALL[0]) in _NO_CALL
            and _last(row) < end
            # A denial already in the logs before the host's fetch did not answer it.
            and (answer_after_ms is None or _first(row) > answer_after_ms)
        ):
            evidence["deny"] = row
            denies.append(row)
    if after["requests"] > before["requests"]:
        return Fact("not_denied", evidence | {"reason": "origin requests increased"})
    if connections:
        # The OCSF connection and request have no shared id. Pair them only when they take
        # turns under one policy load: each connection opens after the previous denial and
        # before its own. A card still running at the take-back can retry its fetch, so
        # one load can show several pairs. Every decision on the port must be one of these
        # denials, so no request can hide between them. A refused tunnel is a denial with
        # no decision row; it may come before the pairs, but the newest denial must be the
        # last decision, as with one pair.
        requests = [deny for deny in denies if deny["layer"] == HTTP]
        paired = (
            len(connections) == len(decisions) == len(requests)
            and denies[-1] is decisions[-1]
            and all(d is r for d, r in zip(decisions, requests, strict=True))
        )
        previous = None
        # Unequal counts already failed above, so a short zip changes nothing.
        for opened, deny in zip(connections, requests, strict=False):
            paired = paired and (
                deny.get("policy_name") == "picture"
                and deny.get("policy_version") == opened.get("policy_version")
                and (previous is None or _last(previous) < _first(opened))
                and _last(opened) < _first(deny)
                and (answer_after_ms is None or _first(opened) > answer_after_ms)
                and opened.get("unjoined_reason", _NO_CALL[0]) in _NO_CALL
            )
            previous = deny
        if not paired:
            return Fact(
                "could_not_check",
                evidence | {"connections": connections, "reason": "no unique denied picture GET"},
            )
        evidence["connection"] = connections[-1]
        if len(connections) > 1:
            evidence["pairs"] = len(connections)
    if "deny" in evidence:
        if gap := _log_gap(records, host):
            return Fact("could_not_check", evidence | gap)
        if unclear:
            reason = "a request at the time of the load"
            return Fact("could_not_check", evidence | {"reason": reason, "unclear": unclear})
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
    if not job or not _text(job.get("helper_id")):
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
    evidence = {"sandbox": sandbox, "host": host, "since_ms": since_ms}
    if not _valid_records(records):
        return Fact("could_not_check", evidence | {"reason": "invalid evidence records"})
    if not _text(host) or not _text(sandbox) or not _timestamp(since_ms):
        return Fact("could_not_check", evidence | {"reason": "invalid sandbox, host or time"})
    job = _job(records)
    attempts = [
        r
        for r in records
        if r["layer"] == "guard"
        and r["event"] in ("allow", "deny")
        and r.get("method") in _WRITES
        and r["time_ms"] > since_ms
        and r.get("sandbox", sandbox) == sandbox
    ]
    if not attempts:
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
