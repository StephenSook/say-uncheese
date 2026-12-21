"""Collect one broker attempt. Source suffixes count lines or array entries from one."""

import json
import re
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit

from services.broker.grants import ENDPOINT_FIELDS
from services.guard.gen.sandbox_pb2 import NetworkEndpoint

POLICY = {"PROPOSED", "APPROVED", "REJECTED", "LOADED"}
NETWORK = "openshell_network"
HTTP = "openshell_http"
CONFIG = "openshell_policy"
WORKER = "/usr/local/libexec/say-uncheese/card-worker"
# OpenClaw gives each helper its skills here.
_SKILLS = "/sandbox/workspace/.openclaw/sandbox-skills/skills/"
# These tools are finished when they answer, and they leave no program running. OpenClaw
# gives their answers no exit code, and a status only when they fail.
_READERS = ("ls", "read")
_ENTRY_BYTES = 1 << 20
_ENTRY_COUNT = 100_000


# Lines that every sandbox writes and that cannot describe a picture transfer. They stay
# gaps, so nothing is dropped. Any other line could hide a transfer and must not match.
_ROUTINE = re.compile(
    r"\[[0-9]+\.[0-9]{3}\] \[sandbox\] \[OCSF *\] \[ocsf\] "
    r"(?:"
    r"CONFIG:(?:CONFIGURED|DETECTED|DISABLED|ENABLED|NAT64_PREFIXES|OBSERVATION|PUBLISHED|READY) .*"
    r"|EVENT \[INFO\] ssh relay (?:open|closed) \([^()]*\)"
    r"|NET:(?:LISTEN|OPEN) \[INFO\] 127\.0\.0\.1:[0-9]+"
    # The same call to the sandbox's own gateway, as Docker Desktop names it.
    r"|NET:OPEN \[INFO\] host\.docker\.internal:17691"
    r"|NET:REFUSE \[MED\] DENIED [\w.-]+ \[reason:policy_dns_ineligible\]"
    r"|PROC:(?:LAUNCH|TERMINATE) .*"
    r"|SSH:(?:FAIL|LISTEN|OPEN) .*)"
)


# A routine start must not carry a connection's end or a second record past the reader. A
# host name may hold any of these words, but only these three sentences name a host.
_HOST = r"[\w-]+(?:\.[\w-]+)+"
_NAMED = re.compile(
    rf"(?:CONFIG:[A-Z]+ \[INFO\] Policy DNS (?:mapped (?={_HOST} resolved=)"
    rf"|staged unapproved name (?={_HOST} synthetic=))"
    rf"|NET:REFUSE \[MED\] DENIED (?={_HOST} \[reason:)){_HOST}"
)
_ENDING = re.compile(r"(?i)\[OCSF|connection|generation|stale|tunnel|(?:NET|HTTP):[A-Z]")


def _routine(line):
    if not _ROUTINE.fullmatch(line):
        return False
    text = line.partition("[ocsf] ")[2]
    named = _NAMED.match(text)
    # Position 1 skips the record's own "NET:" marker.
    return not _ENDING.search(text, named.end() if named else 1)


class _Invalid(ValueError):
    """A safe reason to publish for an unreadable record."""


def _ms(iso):
    if not isinstance(iso, str) or re.search(r"[.,][0-9]{10}", iso):
        raise _Invalid("invalid_time")
    stamp = datetime.fromisoformat(iso)
    return (stamp - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(milliseconds=1)


def _record(layer, event, source, time_ms=None, **details):
    if time_ms is not None and (type(time_ms) is not int or not -(2**63) <= time_ms < 2**63):
        raise _Invalid("invalid_time")
    return dict(details, layer=layer, event=event, source=source, time_ms=time_ms)


def _gap(source, reason, time=None, layer="evidence"):
    return _record(layer, "gap", source, time, gap=reason, count=1, joined=False)


def _pick(obj, names):
    if not isinstance(obj, dict):
        raise _Invalid("invalid_record")
    return {key: obj[key] for key in names.split() if key in obj}


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise _Invalid("invalid_json")
    return obj


def _json(text):
    try:
        obj = json.loads(text, object_pairs_hook=_unique)
        # Receipts require finite numbers and valid UTF-8, even for escaped text.
        json.dumps(obj, ensure_ascii=False, allow_nan=False).encode()
        return obj
    except (ValueError, RecursionError) as exc:
        raise _Invalid("invalid_json") from exc


def _check_depth(value, remaining=64):
    # Copying a receipt uses more stack frames per container than encoding JSON.
    if not isinstance(value, (dict, list)):
        return
    if not remaining:
        raise _Invalid("json_too_deep")
    for child in value.values() if isinstance(value, dict) else value:
        _check_depth(child, remaining - 1)


def _parse(source, data, parser, *, text=False):
    try:
        if isinstance(data, bytes):
            data = data.decode()
            if not text:
                data = _json(data)
        if not text and not isinstance(data, dict):
            raise _Invalid("invalid_record")
        _check_depth(data)
        result = parser(source, data)
        return result if isinstance(result, list) else [result]
    except _Invalid as exc:
        reason = str(exc)
    except UnicodeDecodeError:
        reason = "invalid_utf8"
    except (KeyError, TypeError, AttributeError, ValueError, IndexError, OverflowError):
        reason = "invalid_record"
    gap = _gap(source, reason)
    if parser is _sandbox and isinstance(data, str) and _routine(data):
        gap["routine"] = True
    if parser is _transcript and reason == "invalid_json" and isinstance(data, str):
        # A loose decode may only block a window. Never publish its fields.
        try:
            data = json.loads(data)
        except (ValueError, RecursionError):
            return [gap]
    if parser is _transcript and isinstance(data, dict):
        # A bad session, role or unrelated deep field cannot erase a visible call.
        time = data.get("created_at")
        event = data.get("event")
        msg = event.get("message") if isinstance(event, dict) else None
        blocks = msg.get("content") if isinstance(msg, dict) else None
        if type(time) is int and -(2**63) <= time < 2**63 and isinstance(blocks, list):
            if any(isinstance(b, dict) and b.get("type") == "toolCall" for b in blocks):
                gap.update(time_ms=time, blocks_window=True)
    return [gap]


def _array(stream, name, parser):
    """Split at outer commas only. Keep scanning past oversized entries without storing them."""
    entry = bytearray()
    started = closed = quoted = escaped = False
    depth = count = 0
    for block in iter(lambda: stream.read(65536), b""):
        for char in block:
            if not quoted and char in b" \r\n\t" and not entry:
                continue
            if not started:
                if char != ord("["):
                    raise _Invalid("invalid_array")
                started = True
                continue
            if closed:
                raise _Invalid("invalid_array")
            if not quoted and not depth and char in b",]":
                closed = char == ord("]")
                if closed and not count and not entry:
                    continue
                count += 1
                source = f"{name}:{count}"
                if count > _ENTRY_COUNT:
                    yield _gap(source, "too_many_entries")
                    return
                if len(entry) > _ENTRY_BYTES:
                    yield _gap(source, "entry_too_large")
                else:
                    yield from _parse(source, bytes(entry), parser)
                entry.clear()
                continue
            if len(entry) <= _ENTRY_BYTES:
                entry.append(char)
            if escaped:
                escaped = False
            elif quoted and char == ord("\\"):
                escaped = True
            elif char == ord('"'):
                quoted = not quoted
            elif not quoted and char in b"[{":
                depth += 1
            elif not quoted and char in b"]}" and depth:
                depth -= 1
    if not closed:
        raise _Invalid("invalid_array")


def _read(path, parser, *, array=False):
    """Isolate bad rows. Only a literal LF ends a log line, even inside Unicode text."""
    records = []
    try:
        if array:
            with path.open("rb") as stream:
                records.extend(_array(stream, path.name, parser))
        elif path.suffix == ".json":
            return _parse(path.name, path.read_bytes(), parser)
        else:
            with path.open("rb") as stream:
                for i, line in enumerate(stream, 1):
                    line = line.removesuffix(b"\n").removesuffix(b"\r")
                    records.extend(
                        _parse(f"{path.name}:{i}", line, parser, text=path.suffix != ".jsonl")
                    )
    except FileNotFoundError:
        records.append(_gap(path.name, "missing"))
    except OSError:
        records.append(_gap(path.name, "unreadable"))
    except UnicodeDecodeError:
        records.append(_gap(path.name, "invalid_utf8"))
    except _Invalid as exc:
        records.append(_gap(path.name, str(exc)))

    # Keep a reference so a gap follows its anchor when a mirror shifts the time.
    first = next((row for row in records if row["time_ms"] is not None), None)
    previous = None
    for row in records:
        if row["time_ms"] is not None:
            previous = row
        elif first is not None:
            row["_position"] = (first, -1) if previous is None else (previous, 0)
    return records


def _transcript(source, row):
    if not isinstance(row.get("event"), dict):
        flags = (
            "too_large",
            "packed_too_large",
            "unpack_error",
            "missing",
            "truncated",
            "transcript_truncated",
            "transcript_error",
        )
        reason = next((flag for flag in flags if row.get(flag)), "unreadable")
        return _gap(source, reason, row.get("created_at"), "agent")
    msg = row["event"]["message"]
    time = row["created_at"]
    if type(time) is not int or not isinstance(msg["content"], list):
        raise _Invalid("invalid_record")
    session = row.get("session_id")
    if session is not None and not isinstance(session, str):
        raise _Invalid("invalid_session")

    def entry(event, key, **details):
        if not isinstance(key, str) or not key.strip():
            raise _Invalid("invalid_call_id")
        return _record(
            "agent",
            event,
            source,
            time,
            session=session,
            tool_call_id=key,
            joined=False,
            partners=[],
            **details,
        )

    role = msg["role"]
    if role not in {"assistant", "toolResult"}:
        raise _Invalid("unhandled_role")
    records, texts = [], []
    for index, block in enumerate(msg["content"]):
        try:
            if role == "toolResult":
                if block["type"] != "text" or not isinstance(block["text"], str):
                    raise _Invalid("non_text_block")
                texts.append(block["text"])
            else:
                if block["type"] != "toolCall":
                    raise _Invalid("non_call_block")
                command = block.get("arguments", {}).get("command")
                workdir = block.get("arguments", {}).get("workdir")
                name = block["name"]
                if (
                    not isinstance(name, str)
                    or not name.strip()
                    or (command is not None and not isinstance(command, str))
                    or (workdir is not None and not isinstance(workdir, str))
                ):
                    raise _Invalid("invalid_call")
                call = entry("call", block["id"], tool=name, command=command, result=None)
                if workdir is not None:
                    call["workdir"] = workdir
                records.append(call)
        except (_Invalid, KeyError, TypeError, AttributeError) as exc:
            reason = str(exc) if isinstance(exc, _Invalid) else "invalid_block"
            gap = _gap(source, reason, time) | {"block_index": index}
            if isinstance(block, dict) and block.get("type") == "toolCall":
                gap["blocks_window"] = True
            records.append(gap)
    if role == "toolResult":
        details = msg.get("details")
        if not isinstance(details, dict):
            details = {}
        records.append(
            entry(
                "result",
                msg["toolCallId"],
                result="\n".join(texts),
                result_source=source,
                result_tool=msg.get("toolName"),
                status=details.get("status"),
                exit_code=details.get("exitCode"),
            )
        )
    return records or [_gap(source, "empty_message", time)]


def _finished(result):
    if result["result_tool"] in _READERS and result["status"] in (None, "error"):
        return True
    return result["status"] == "completed" and type(result["exit_code"]) is int


def _calls(rows):
    counts = Counter(
        (r["session"], r["tool_call_id"], r["event"]) for r in rows if r["event"] != "gap"
    )
    pending = {}
    for row in rows:
        if row["event"] == "gap":
            yield row
            continue
        key = row.pop("session"), row["tool_call_id"]
        if not key[0] or not key[0].strip():
            reason = "missing_session"
        elif row["event"] == "result" and not _finished(row):
            reason = "incomplete_result"
        elif counts[*key, "call"] != 1 or counts[*key, "result"] != 1:
            row["unjoined_reason"] = "missing_or_ambiguous_partner"
            yield row
            continue
        elif row["event"] == "call":
            pending[key] = row
            yield row
            continue
        elif key not in pending or row["time_ms"] < pending[key]["time_ms"]:
            reason = "result_before_call"
        elif row["result_tool"] != pending[key]["tool"]:
            reason = "tool_mismatch"
        else:
            pending[key].update(_pick(row, "result result_source exit_code"), end_ms=row["time_ms"])
            continue
        yield row
        yield _gap(row["source"], reason, row["time_ms"])


def _link(event, call, rule):
    call["joined"] = True
    call["partners"].append(event["source"])
    if "sandbox_source" in event:
        call["partners"].append(event["sandbox_source"])
    event.update(
        joined=True, join_rule=rule, tool_call_id=call["tool_call_id"], call_source=call["source"]
    )


def _active(call, time):
    # A missing or unproven result leaves the call open.
    return call["time_ms"] <= time <= call.get("end_ms", time)


def _commands(skill, script, args):
    """The ways a helper may write this command: from any folder, and by its own folder."""
    home, short = _SKILLS + skill, f"skills/{skill}"
    full = {f"cd {home} && python3 {script} {args}", f"python3 {home}/{script} {args}"}
    workspace = {f"cd {short} && python3 {script} {args}", f"python3 {short}/{script} {args}"}
    # A call without a folder starts in the workspace.
    return full, {None: workspace, home: {f"python3 {script} {args}"}}


def _command(call):
    return (call.get("command") or "").replace("python3 -B ", "python3 ", 1)


def _ran(call, commands):
    """The call ran this one script with exactly these arguments, by any of its paths."""
    full, by_folder = commands
    folder = call.get("workdir")
    folder = folder and folder.removesuffix("/")
    known = full | by_folder.get(folder, set())
    return call.get("tool") == "exec" and _command(call) in known


def _times(event):
    return {event["time_ms"], event.get("sandbox_time_ms", event["time_ms"])}


def _window(calls, event):
    times = _times(event)
    matches = [c for c in calls if any(_active(c, t) for t in times)]
    if len(matches) > 1:
        event["unjoined_reason"] = "overlapping_calls"
    elif matches and "end_ms" in matches[0] and matches[0]["tool"] == "exec":
        if all(_active(matches[0], t) for t in times):
            return matches[0]
        event["unjoined_reason"] = "mirror_outside_window"
    return None


def _access(events, calls, transcript, path):
    """Only OpenShell can supply the proposal id. Output can corroborate a weaker match."""
    proposals = [r for r in events if r["event"] == "PROPOSED"]
    counts = Counter(r["chunk_id"] for r in proposals)
    by_chunk = {p["chunk_id"]: p for p in proposals if counts[p["chunk_id"]] == 1}
    args = f"--method GET --path {path}"
    commands = _commands("openshell-request-access", "ask_access.py", args)
    asks = [c for c in calls if _ran(c, commands)]
    retired = {
        r["chunk_id"]
        for r in events
        # The gateway's own auto-reject, from its audit file or a [gateway] line in
        # the sandbox log stream (whose source tag comes from the log record, not text).
        if r["event"] == "REJECTED"
        and r["origin"] == "gateway"
        and "unjoined_reason" not in r
        and r.get("actor") == "gateway:auto"
        and isinstance(reason := r.get("rejection_reason"), str)
        and re.fullmatch(r"superseded by chunk [A-Za-z0-9_-]+", reason)
    }
    # Count before checking mirrors, overlaps or output. Losing one possible
    # link to a conflict must never make a different proposal unique.
    trusted = [
        p
        for p in proposals
        if not p["source"].startswith("sandbox-logs.txt:")
        and p.get("process") == WORKER
        and p.get("method") == "GET"
        and p.get("path") == path
    ]
    trusted.sort(key=lambda p: p["time_ms"])
    remaining = [p for p in trusted if p["chunk_id"] not in retired]
    candidates = Counter(
        id(call) for call in asks for p in remaining if _active(call, p["time_ms"])
    )

    problems = []
    for call in asks:
        if candidates[id(call)] > 1:
            problems.append(_gap(call["source"], "ambiguous_proposal", call["time_ms"]))
    claims = Counter()
    asked = commands[0].union(*commands[1].values())
    # An orphaned result can still contradict another claim, and so can an ask by another
    # tool or in another folder. A duplicate result must not clear a veto by breaking its
    # own call pairing.
    for row in transcript:
        if row["event"] != "result" and _command(row) not in asked:
            continue
        for line in (row.get("result") or "").split("\n"):
            if line.startswith("chunk="):
                claims[line.removeprefix("chunk=")] += 1

    links = {}
    for proposal in remaining:
        chunk = proposal["chunk_id"]
        if "unjoined_reason" in proposal or not chunk or counts[chunk] != 1:
            continue
        call = _window(calls, proposal)
        if not call or candidates[id(call)] != 1:
            continue
        source = proposal.get("proposal_source")
        output = [s for s in call["result"].split("\n") if s.startswith("chunk=")]
        # The helper prints each submission, including those the gateway superseded.
        chunks = [p["chunk_id"] for p in trusted if _active(call, p["time_ms"])]
        expected = [f"chunk={c}" for c in chunks]
        if (
            chunks[-1] != chunk
            or any(claims[c] > 1 for c in chunks)
            or ((output or len(chunks) > 1) and output != expected)
        ):
            problems.append(_problem(proposal, "conflicting_output"))
            continue
        if source:
            rule = "openshell_proposal_window"
        else:
            # Do not fall back when a conflicting text proposal exists.
            if any(p["source"].startswith("sandbox-logs.txt:") for p in proposals):
                continue
            if not output:
                problems.append(_problem(proposal, "missing_output"))
                continue
            rule, source = "agent_output_window", proposal["source"]
        links[chunk] = call, rule, source, max(_times(proposal))

    for event in events:
        if event["event"] not in {"PROPOSED", "APPROVED", "REJECTED"} or "unjoined_reason" in event:
            continue
        chunk = event["chunk_id"]
        proposal = by_chunk.get(chunk)
        if not chunk or not proposal:
            continue
        if proposal.get("unjoined_reason") == "overlapping_calls":
            event["unjoined_reason"] = "overlapping_calls"
        elif "unjoined_reason" in proposal:
            continue
        for name in ("path", "method", "host", "port", "process"):
            if name in event and name in proposal and event[name] != proposal[name]:
                values = [event[name], proposal[name]]
                problems.append(_problem(event, "conflicting_" + name, values=values))
                break
        if chunk not in links or "unjoined_reason" in event:
            continue
        call, rule, source, time = links[chunk]
        if event is not proposal:
            if min(_times(event)) < time or _window(calls, event) is not call:
                continue
        _link(event, call, rule)
        event["proposal_source"] = source
    events.extend(problems)


def _join(events, transcript, job):
    if job["event"] != "job":
        return
    job_id, path = job["job_id"], job["picture_path"]
    makes = _commands("make-card", "make_card.py", f"--job {job_id} --recipe {job['recipe_id']}")
    calls = [c for c in transcript if c["event"] == "call" or c.get("blocks_window")]
    _access(events, calls, transcript, path)
    paths = {path, f"/intake/{job_id}", f"/intake/{job_id}/plan"}
    for event in events:
        if "unjoined_reason" in event:
            continue
        if event["layer"] == NETWORK and event.get("process") == WORKER:
            rule = "unique_window"
        elif event["layer"] == HTTP and event["path"] in paths:
            rule = "window_no_process"
        else:
            continue
        call = _window(calls, event)
        if call and _ran(call, makes):
            _link(event, call, rule)
    events.extend(
        [
            _gap(r["source"], r["unjoined_reason"], r["time_ms"])
            for r in events
            if r.get("unjoined_reason") in {"overlapping_calls", "mirror_outside_window"}
        ]
    )


_LOG = re.compile(
    r"\[([0-9]+)\.([0-9]+)\] \[(sandbox|gateway)\] \[OCSF *\] \[ocsf\] "
    r"(NET|HTTP|CONFIG):(\w+) \[(\w+)\] (.*)"
)
_TARGET = r" on ([\w.-]+):([0-9]+) \[GET (\S+)\] by (\S+)"
_PROPOSAL = r"agent_authored proposal chunk:([\w-]+)"
_APPROVAL = r"chunk:([\w-]+) approved"
_REJECTION = r"chunk:([\w-]+) rejected"
# OpenShell quotes the reviewer's reason, or says there was none.
_REASON = r' reason:(?:"(.*)"|\(no guidance\))'
# A bracket value escapes backslashes, brackets and spaces.
_ESCAPED = r"((?:[^\\\]\s]|\\.)*)"


def _unescape(value):
    return re.sub(
        r"\\(?:u\{([0-9a-f]+)\}|(.))", lambda m: chr(int(m[1], 16)) if m[1] else m[2], value
    )


def _problem(row, reason, **details):
    row["unjoined_reason"] = reason
    row.pop("refused_by", None)
    return _gap(row["source"], reason, row["time_ms"]) | details


def _rejection(row, text, sandbox_log):
    if sandbox_log:
        if actor := re.search(r" actor:([^\s\]]+)\]$", text):
            row["actor"] = actor[1]
        if reason := re.search(r" rejection_reason:([^\]]+?) actor:[^\s\]]+\]$", text):
            row["rejection_reason"] = reason[1].replace(r"\u{20}", " ")
    elif text.startswith("already covered by approved chunk "):
        # Coverage in the message can explain a duplicate, even without a reason field.
        row.setdefault("rejection_reason", text)
    # Only the gateway's record names who rejected the draft. The sandbox writes its own
    # record while the helper waits on the draft, and it never has one (OpenShell 0.1.12).
    needed = ("chunk_id", "rejection_reason", "actor")
    if row["origin"] == "sandbox":
        needed = needed[:2]
    missing = [
        name for name in needed if not isinstance(row.get(name), str) or not row[name].strip()
    ]
    if missing:
        return [row, _problem(row, "incomplete_rejection", missing=missing)]
    reason = row["rejection_reason"].replace(r"\u{20}", " ")
    if reason.startswith("already covered by approved chunk "):
        row["outcome"] = "duplicate"
    else:
        row["refused_by"] = CONFIG
    return row


def _policy(row, chunk, *, sandbox_log=False, info=True):
    action, text = row["event"], row["message"] or ""
    if action not in POLICY:
        raise _Invalid("unknown_state")
    row["chunk_id"] = chunk
    if action == "LOADED":
        return row

    prefix = {"PROPOSED": _PROPOSAL, "APPROVED": _APPROVAL, "REJECTED": _REJECTION}[action]
    target = re.match(prefix, text)
    rejected = action == "REJECTED"
    draft = re.match(rf"gateway {action.lower()} draft chunk ([\w-]+):", text)
    leading = target or draft
    if sandbox_log and leading:
        row["chunk_id"] = leading[1]
    ids = re.findall(r"\[chunk_id:([^\s\]]+)", text)
    if leading:
        ids.insert(0, leading[1])
    if chunk:
        ids.append(chunk)
    if len(set(ids)) > 1:
        return [row, _problem(row, "conflicting_chunk_id", values=list(dict.fromkeys(ids)))]

    if target:
        if rejected:
            # The sandbox's own rejection is written at LOW and carries no actor.
            tail = r" \[chunk_id:\1 rejection_reason:" + _ESCAPED + r"\]"
            pattern = prefix + _TARGET + _REASON + (tail if sandbox_log else "")
        else:
            pattern = prefix + _TARGET + (r" \[chunk_id:\1\]" if sandbox_log else "")
        match = re.fullmatch(pattern, text)
        if (
            row["origin"] != "sandbox"
            or not (info or rejected)
            or not match
            or match[1] != row["chunk_id"]
        ):
            return [row, _problem(row, "invalid_policy_target")]
        row.update(
            host=match[2].lower(), port=int(match[3]), method="GET", path=match[4], process=match[5]
        )
        if rejected and sandbox_log:
            # OpenShell writes the quoted reason and the bracket from one string.
            reason = _unescape(match[7])
            if (match[6] or "") != reason:
                return [row, _problem(row, "conflicting_rejection_reason")]
            row["rejection_reason"] = reason
        if sandbox_log and action == "PROPOSED":
            row.update(proposal_source=row["source"], proposal_time_ms=row["time_ms"])
    elif draft:
        for name in ("endpoints", "binaries"):
            if text.count(f"{name}=[") > 1:
                return [row, _problem(row, "conflicting_" + name)]
        allows = re.findall(r"allow=\[(\S+) ([^\s\]]+)\]", text)
        for method, path in allows:
            for name, value in (("method", method), ("path", path)):
                if name in row and row[name] != value:
                    return [row, _problem(row, "conflicting_" + name, values=[row[name], value])]
                row[name] = value
        if endpoint := re.search(r"endpoints=\[([\w.-]+):([0-9]+) ", text):
            row.update(host=endpoint[1].lower(), port=int(endpoint[2]))
        if binary := re.search(r"binaries=\[([^\]]+)\]", text):
            row["process"] = binary[1]
    if action == "REJECTED":
        return _rejection(row, text, sandbox_log)
    return row


def _event(layer, action, source, time, origin, message, **fields):
    if type(time) is not int or any(isinstance(v, (list, dict)) for v in fields.values()):
        raise _Invalid("invalid_record")
    row = _record(
        layer, action, source, time, origin=origin, message=message, joined=False, **fields
    )
    if action == "deny":
        row["refused_by"] = layer
    return row


def policy_hashes(row):
    fields = ("policy_hash", "hash", "top_level_policy_hash", "top_level_hash")
    hashes = [row[k] for k in fields if k in row]
    for key in ("message", "sandbox_message"):
        if isinstance(text := row.get(key), str):
            # Keep an empty value for a broken tag so another hash cannot hide it.
            hashes.extend(re.findall(r"(?:\[|\s)(?:policy_)?hash:(?:([^\s\]]+)\])?", text))
    return hashes


def _structured(source, obj):
    kind, time = obj["class_name"], obj["time"]
    extra = obj.get("unmapped", {})
    meta = obj.get("metadata", {})
    origin = "gateway" if source.startswith("gateway-ocsf.jsonl:") else "sandbox"
    if kind == "API Activity" and origin == "gateway":
        return _event(
            "gateway",
            "request",
            source,
            time,
            origin,
            obj.get("message"),
            request_id=meta.get("correlation_uid"),
            status=obj["status"],
            status_detail=obj.get("status_detail"),
            operation=obj.get("api", {}).get("operation"),
        )
    names = "policy_hash hash helper_id"
    if kind == "Network Activity":
        names += " stale captured_generation current_generation"
    fields = {"uid": meta.get("uid"), **_pick(extra, names)}
    for name, value in _pick(obj, names).items():
        native = fields.setdefault(name, value)
        if type(native) is not type(value) or native != value:
            fields["top_level_" + name] = value
            fields["unjoined_reason"] = "conflicting_" + name
    if kind == "Device Config State Change":
        fields.update(_pick(extra, "chunk_id actor rejection_reason"))
        row = _event(
            CONFIG, obj["state"].upper(), source, time, origin, obj.get("message"), **fields
        )
        return _policy(row, fields.get("chunk_id"))
    if kind not in {"Network Activity", "HTTP Activity"}:
        raise _Invalid("unknown_class")
    action = {"Allowed": "allow", "Denied": "deny"}.get(obj.get("action"))
    if not action:
        raise _Invalid("unknown_action")
    dst = obj.get("dst_endpoint", {})
    fields.update(host=(dst.get("domain") or "").lower(), port=dst.get("port"))
    firewall = obj.get("firewall_rule")
    # A missing or malformed label must not erase an allow.
    if isinstance(firewall, dict) and isinstance(firewall.get("name"), str):
        version = firewall.get("version")
        if version is None or isinstance(version, str):
            fields.update(policy_name=firewall["name"], policy_version=version)
    if kind == "Network Activity":
        layer = NETWORK
        message = obj.get("message")
        if action == "allow":
            fields["inspected"] = message == f"CONNECT_L7 allowed {fields['host']}:{fields['port']}"
        if isinstance(message, str) and "policy generation is stale" in message:
            fields["stale"] = True
            for name in ("captured_generation", "current_generation"):
                for value in re.findall(rf"(?:\[|\s){name}:([^\s\]]*)", message):
                    if not re.fullmatch("[0-9]+", value):
                        fields["unjoined_reason"] = "invalid_" + name
                    elif fields.setdefault(name, int(value)) != int(value):
                        fields["unjoined_reason"] = "conflicting_" + name
        process = obj.get("actor", {}).get("process", {})
        fields.update(process=process.get("name", ""), pid=process.get("pid"))
        if "http_request" in obj:
            fields["carries_request"] = True  # A plain connection has none.
    else:
        if extra.get("http_event_kind", "decision") != "decision":
            raise _Invalid("non_decision")
        layer = HTTP
        request = obj["http_request"]
        fields.update(method=request["http_method"], path=request["url"]["path"])
    return _event(layer, action, source, time, origin, obj.get("message"), **fields)


def _policy_name(target):
    # Only the tag immediately following the endpoint counts, never reason text.
    match = re.match(r"\S+ \[policy:([^\s\]]+) engine:[\w-]+\](?: |$)", target)
    return match[1] if match else None


def _sandbox(source, line):
    if line.count("[OCSF") > 1:
        raise _Invalid("joined_records")
    match = _LOG.fullmatch(line)
    if not match:
        raise _Invalid("unparsed_log")
    sec, ms, origin, kind, action, level, text = match.groups()
    if len(sec) > 16 or len(ms) != 3:
        raise _Invalid("invalid_time")
    time = int(sec) * 1000 + int(ms)
    if time >= 2**63:
        raise _Invalid("invalid_time")
    if kind == "CONFIG":
        row = _event(CONFIG, action, source, time, origin, text)
        return _policy(row, None, sandbox_log=True, info=level == "INFO")
    verdict, _, rest = text.partition(" ")
    decision = {"ALLOWED": "allow", "DENIED": "deny"}.get(verdict)
    if not decision:
        raise _Invalid("unknown_action")
    if kind == "NET":
        if action != "OPEN":
            raise _Invalid("unknown_action")
        # Anchor the process at the first token. Never search a suffix for a PID.
        process, arrow, target = rest.partition(" -> ")
        match = re.fullmatch(r"([^\s()]++)\(([0-9]++)\)", process)
        # A stale tunnel closes without naming a process.
        generations = {}
        if not arrow and decision == "deny":
            closure = re.fullmatch(
                r"[\w.-]+:[0-9]+ \[policy:[^\]]+\] \[reason:L7 tunnel closed "
                r"before inspection because policy changed: policy generation is stale "
                r"\[captured_generation:([0-9]+) current_generation:([0-9]+)\]\]",
                rest,
            )
            if not closure:
                raise _Invalid("invalid_network")
            generations = dict(
                stale=True, captured_generation=int(closure[1]), current_generation=int(closure[2])
            )
            target = rest
        elif not match or not arrow or " -> " in target:
            raise _Invalid("invalid_network")
        try:
            endpoint = urlsplit("//" + target.partition(" ")[0])
            if not endpoint.hostname or endpoint.port is None:
                raise ValueError
            return _event(
                NETWORK,
                decision,
                source,
                time,
                origin,
                text,
                host=endpoint.hostname,
                port=endpoint.port,
                policy_name=_policy_name(target),
                process=match[1] if match else "",
                pid=int(match[2]) if match else None,
                **generations,
            )
        except ValueError as exc:
            raise _Invalid("invalid_network") from exc
    if re.search(r"\[http_event_kind:(?!decision[ \]])", text):
        raise _Invalid("non_decision")
    method, _, target = rest.partition(" ")
    try:
        url = urlsplit(target.partition(" ")[0])
        if method != action or not url.hostname or url.scheme not in {"http", "https"}:
            raise ValueError
        return _event(
            HTTP,
            decision,
            source,
            time,
            origin,
            text,
            method=method,
            host=url.hostname,
            port=url.port or (443 if url.scheme == "https" else 80),
            path=url.path,
            policy_name=_policy_name(target),
        )
    except ValueError as exc:
        raise _Invalid("invalid_http") from exc


_TARGET_FIELDS = ("host", "port", "process", "pid", "method", "path")


def _signature(row):
    names = ("origin", "layer", "event", "chunk_id")
    if row["event"] != "REJECTED":
        names += _TARGET_FIELDS
    return tuple(row.get(k) for k in names)


# OpenShell writes each event twice: one record, then one log line. They are 0 or 1 ms apart,
# but on a busy machine the line can come later (up to 6 ms in 49 saved folders). A line
# without its record has not been seen.
LATE_MS = 20


def _mirror_key(row):
    # Compare the endpoint and decision after pairing. Keep them in the
    # within-source signature so that different events cannot collapse.
    if row.get("layer") in (NETWORK, HTTP):
        return tuple(row.get(k) for k in ("origin", "layer", "process", "pid", "method", "path"))
    if row["event"] == "LOADED":
        return row["origin"], row["layer"], row["event"]
    return _signature(row)


def _late_copies(events, rows):
    """Pair a late log line with its event, if each is the only choice for the other.

    The two must name the same endpoint, decision, policy and generations. Anything unclear
    stays two records, which can stop a verdict but cannot make one.
    """
    names = ("event", "host", "port", "stale", "captured_generation", "current_generation")

    def key(row):
        return _mirror_key(row), *(row.get(k) for k in names), frozenset(policy_hashes(row))

    free = defaultdict(list)
    for event in events:
        free[key(event)].append(event)
    found = [
        (row, [e for e in free.get(key(row), ()) if 1 < row["time_ms"] - e["time_ms"] <= LATE_MS])
        for row in rows
    ]
    uses = Counter(id(e) for _, matches in found for e in matches)
    return [
        (row, matches) for row, matches in found if len(matches) == 1 and uses[id(matches[0])] == 1
    ]


def _deduplicate(rows, field):
    """Keep conflicts visible so their mirrors cannot become standalone evidence."""
    first = {}
    result = []
    for row in rows:
        key = row.get(field)
        if not key and row.get("layer") in (NETWORK, HTTP, CONFIG) and row["event"] != "gap":
            key = _signature(row), row["time_ms"]
        if not key:
            result.append(row)
            continue
        if key not in first:
            first[key] = row
            result.append(row)
            continue
        original = first[key]
        if row == original | {"source": row["source"]}:
            reason = "duplicate_" + field
            result.append(
                _gap(row["source"], reason, row["time_ms"]) | {"first": original["source"]}
            )
            if field == "log" and row["event"] == "PROPOSED":
                original["unjoined_reason"] = reason
        else:
            reason = "conflicting_" + field
            result.append(row)
            result.append(_problem(original, reason, other=row["source"]))
            row.pop("refused_by", None)
            row["unjoined_reason"] = reason
    return result


def _merge_picture_event(event, row):
    """Keep what the record says. The line can contradict it, but never complete it.

    A late line can stand beside the record of another event. What only the line says is
    then not a fact about this event.
    """
    own = policy_hashes(event)
    event["sandbox_message"] = row["message"]
    hashes = list(dict.fromkeys(own + policy_hashes(row)))
    if hashes:
        event["policy_hashes"] = hashes
        if len(hashes) > 1 or not own:
            yield _problem(event, "mirror conflict: policy_hash", values=hashes)
    if event["event"] == "LOADED":
        return
    if not event.get("message"):
        yield _problem(event, "mirror conflict: message", values=[None, row["message"]])
    event["sandbox_host"] = row["host"]
    # Only the connection exception depends on this label. A confirmed HTTP
    # allow still counts even when the two sources disagree on its policy.
    if (
        (event["layer"], event["event"]) in ((NETWORK, "allow"), (HTTP, "deny"))
        and event.get("policy_name") == "picture"
        and row.get("policy_name") != "picture"
    ):
        yield _problem(event, "mirror conflict: policy_name")
    for name in (
        "event",
        "host",
        "port",
        "captured_generation",
        "current_generation",
        "stale",
    ):
        if name not in row:
            continue
        if type(event.get(name)) is not type(row[name]) or event[name] != row[name]:
            field = "decision" if name == "event" else name
            values = [event.get(name), row[name]]
            yield _problem(event, "mirror conflict: " + field, values=values)


def _only_host(row, matches):
    """The one host of an unclear line, when only its connection is in doubt.

    This accepts one exact line and one exact record: an allowed connection whose fields
    and whole text agree. Anything more can name a second host, so it names none.
    """
    host, port = row.get("host"), row.get("port")
    line = f"ALLOWED {row.get('process')}({row.get('pid')}) -> {host}:{port}"
    plain = (
        row["layer"] == NETWORK
        and row["event"] == "allow"
        and re.fullmatch(re.escape(line) + r" \[policy:[\w-]+ engine:opa\]", row["message"])
        and all(
            event["layer"] == NETWORK
            and event["event"] == "allow"
            and (event.get("host"), event.get("port")) == (host, port)
            and event.get("message") == f"CONNECT_L7 allowed {host}:{port}"
            and "carries_request" not in event
            for event in matches
        )
    )
    return host if plain else None


def _events(structured, sandbox):
    # Match in both directions before consuming any row. Optional rejection
    # details may disprove a pairing but cannot select one.
    mirrors = defaultdict(list)
    recorded = any(
        row["source"].startswith("ocsf-events.json") and row.get("gap") != "missing"
        for row in structured
    )
    for event in _deduplicate(structured, "uid"):
        if event["event"] != "gap":
            mirrors[_mirror_key(event), event["time_ms"]].append(event)
        yield event

    pairs = []
    singles = []
    uses = Counter()
    for row in _deduplicate(sandbox, "log"):
        if row["event"] == "gap":
            singles.append(row)
            continue
        signature = _mirror_key(row)
        matches = [
            event
            for delta in (0, -1)  # A line never comes before its record.
            for event in mirrors.get((signature, row["time_ms"] + delta), ())
        ]
        if not matches:
            singles.append(row)
            continue
        pairs.append((row, matches))
        uses.update(id(e) for e in matches)

    late = _late_copies(
        [
            event
            for group in mirrors.values()
            for event in group
            if id(event) not in uses and "unjoined_reason" not in event
        ],
        [row for row in singles if row["event"] != "gap" and "unjoined_reason" not in row],
    )
    paired = {id(row) for row, _ in late}
    for row in singles:
        if id(row) in paired:
            continue
        if (
            recorded
            and row["event"] in ("allow", "deny", "LOADED")
            and row.get("origin") == "sandbox"
        ):
            # A line says when it was written, not when the event was. Alone it proves nothing.
            row.setdefault("unjoined_reason", "line_without_record")
            row.pop("refused_by", None)
        yield row
    uses.update(id(event) for _, (event,) in late)
    for row, matches in pairs + late:
        if len(matches) != 1 or uses[id(matches[0])] != 1:
            for event in matches:
                event["unjoined_reason"] = "ambiguous_mirror"
                event.pop("refused_by", None)
            gap = _gap(row["source"], "ambiguous_mirror", row["time_ms"])
            if host := _only_host(row, matches):
                gap["only_host"] = host
            yield gap
            continue
        event = matches[0]
        event.update(sandbox_source=row["source"], sandbox_time_ms=row["time_ms"])
        if id(row) not in paired:
            row["time_ms"] = event["time_ms"]  # Anchor nearby gaps in source order.
        if "unjoined_reason" in row:
            event["unjoined_reason"] = row["unjoined_reason"]
            event.pop("refused_by", None)
        if event.get("layer") in (NETWORK, HTTP) or event["event"] == "LOADED":
            yield from _merge_picture_event(event, row)
            continue
        for name in ("actor", "rejection_reason", "outcome", *_TARGET_FIELDS):
            if name in event and name in row and event[name] != row[name]:
                yield _problem(
                    event,
                    "conflicting_" + name,
                    values=[event[name], row[name]],
                    other=row["source"],
                )
        if "unjoined_reason" not in event:
            event.update(_pick(row, "proposal_source proposal_time_ms actor outcome"))
            if event["event"] == "REJECTED":
                # A target visible only in text can still contradict the proposal.
                event.update(_pick(row, " ".join(_TARGET_FIELDS)))
            if event.get("outcome") == "duplicate":
                event.pop("refused_by", None)


def _guard(source, obj, time):
    action = obj["decision"]
    if action not in {"allow", "deny", "observe"}:
        raise _Invalid("unknown_action")
    key = obj.get("decision_id")
    if key is not None and not isinstance(key, str):
        raise _Invalid("invalid_record")
    return _record("guard", action, source, time, decision_id=key, joined=False)


def _annotation(source, line):
    prefix, sep, payload = line.partition(" log_annotations=")
    if not sep or "interceptor=withdrawal-guard " not in prefix:
        raise _Invalid("unparsed_log")
    row = _guard(source, _json(payload), _ms(prefix.split()[0]))
    if request := re.search(r'\brequest_id="([^"]+)"', prefix):
        row["request_id"] = request[1]
    return row


def _decision(source, obj):
    row = _guard(source, obj, _ms(obj["time"]))
    fields = "time binding_id method phase decision matched_rule_id ledger_revision sandbox"
    row.update(_pick(obj, fields))
    if row["event"] == "deny":
        row["refused_by"] = "guard"
    return row


def _guards(gateway, events):
    requests = defaultdict(list)
    for event in events:
        if event["layer"] == "gateway" and event.get("request_id"):
            requests[event["request_id"]].append(event)
    logs = _read(gateway / "gateway.log", _annotation)
    by_id = defaultdict(list)
    request_counts = Counter(log.get("request_id") for log in logs)
    for log in logs:
        matches = requests.get(log.get("request_id"), [])
        if len(matches) == 1 and request_counts[log["request_id"]] == 1:
            log.update(
                gateway_ocsf_source=matches[0]["source"],
                gateway_status=matches[0]["status"],
                gateway_join_rule="correlation_uid",
            )
        by_id[log.get("decision_id")].append(log)
    decisions = _read(gateway / "decisions.jsonl", _decision)
    counts = Counter(row.get("decision_id") for row in decisions)
    for row in _deduplicate(decisions, "decision_id"):
        key = row.get("decision_id")
        matches = by_id[key]
        if key and counts[key] == len(matches) == 1 and matches[0]["event"] == row["event"]:
            log = matches[0]
            log["time_ms"] = row["time_ms"]
            logs.remove(log)
            row.update(joined=True, join_rule="decision_id", gateway_source=log["source"])
            row.update(
                _pick(log, "request_id gateway_status gateway_ocsf_source gateway_join_rule")
            )
        yield row
    yield from logs
    diagnostic = gateway / "guard.log"
    try:
        data = diagnostic.read_bytes()
    except FileNotFoundError:
        yield _gap(diagnostic.name, "missing")
    except OSError:
        yield _gap(diagnostic.name, "unreadable")
    else:
        yield _record("guard", "diagnostic", diagnostic.name, sha256=sha256(data).hexdigest())


# The watcher logs draft validation failures at either stage. Only approve()
# sends the reviewed draft to the gateway and can see a changed live policy.
_DRAFT_REFUSALS = {
    ("proposed_rule", "Unknown rule fields."),
    ("endpoints", "Expected one endpoint."),
    ("host", "Unexpected host."),
    ("port", "Unexpected ports."),
    ("protocol", "Method checks need REST."),
    ("enforcement", "Traffic can pass unchecked."),
    ("rules", "Expected one allow rule."),
    ("method", "Only reads are allowed."),
    ("path", "Wrong picture path."),
    ("allow", "Unexpected matchers."),
    ("binaries", "Wrong binary list."),
    ("chunk_id", "Expected one pending draft."),
    ("review_token", "Missing review token."),
    ("chunk", "Unknown draft fields."),
    ("candidate_effective_policy", "Cannot prove the reviewed rule in this policy."),
    ("provenance", "Cannot confirm a single supervisor proposal for this draft."),
}
_APPROVAL_REFUSALS = {
    ("shown_sha256", "The draft changed."),
    ("boundary_base", "Invalid boundary."),
    ("prover", "Check could not run."),
    ("prover", "Policy did not pass."),
}


def _refusal_layer(action, field, reason):
    if action == "pending_refused" or not isinstance(field, str) or not field.strip():
        return None
    if not isinstance(reason, str):
        return None
    pair = field, reason
    if pair == ("application_error", "Gateway cannot apply this rule."):
        return "gateway"
    if pair in _DRAFT_REFUSALS or (
        reason == "Unexpected endpoint option."
        and field in NetworkEndpoint.DESCRIPTOR.fields_by_name
        and field not in ENDPOINT_FIELDS
    ):
        return "approver"
    if action == "approve_refused":
        if pair == ("review_token", "The live policy changed."):
            return "gateway"
        if pair in _APPROVAL_REFUSALS:
            return "approver"
    return None


def _approval(source, obj):
    action = obj["event"]
    if action not in {
        "pending_refused",
        "draft_refused",
        "draft_other_path",
        "declined",
        "decision_after_stop",
        "approved",
        "approve_refused",
        "poll_error",
        "start",
        "stop",
    }:
        raise _Invalid("unknown_action")
    fields = _pick(obj, "time chunk_id path policy_version sandbox picture_path approved error")
    row = _record(
        "approver",
        action,
        source,
        _ms(obj["time"]),
        decided_by=obj.get("decided_by"),
        shown_sha256=obj.get("shown_sha256"),
        **fields,
    )
    if action.endswith("_refused"):
        refusal = _pick(obj["refusal"], "field reason fix")
        row["refusal"] = refusal
        field, reason = refusal.get("field"), refusal.get("reason")
        if field == "gateway" and reason == "Gateway request failed.":
            row["outcome"] = "gateway_error"
        elif layer := _refusal_layer(action, field, reason):
            row["refused_by"] = layer
        else:
            row["joined"] = False
            return [row, _problem(row, "unknown_refusal")]
    elif action == "declined":
        for name in ("chunk_id", "shown_sha256", "decided_by"):
            if not isinstance(row.get(name), str) or not row[name].strip():
                return [row, _problem(row, "incomplete_decline", missing=[name])]
        row["refused_by"] = "approver"
    return row


def _approvals(rows):
    """Count one refusal per draft and check, including retried gateway decisions."""
    first = {}
    repeats = {}
    for row in rows:
        chunk = row.get("chunk_id")
        decline = row["event"] == "declined"
        if ("refusal" not in row and not decline) or "unjoined_reason" in row or chunk is None:
            yield row
            continue
        digest = row["shown_sha256"]
        path = row.get("path")
        if any(v is not None and not isinstance(v, str) for v in (chunk, digest, path)):
            yield _gap(row["source"], "invalid_record", row["time_ms"])
            continue
        if not chunk.strip():
            yield row
            continue
        key = row["event"], chunk, digest
        if not decline:
            refusal = row["refusal"]
            key += (path, refusal["field"], refusal["reason"])
        if key not in first:
            first[key] = row
            row["attempts"] = 1
            yield row
            continue
        original = first[key]
        names = ("decided_by", "path", "sandbox", "picture_path", "policy_version", "refusal")
        conflict = next((k for k in names if original.get(k) != row.get(k)), None)
        if conflict:
            yield _problem(original, "conflicting_" + conflict, other=row["source"])
            continue
        original["attempts"] += 1
        if key not in repeats:
            reason = "repeated_refusal" if "refused_by" in row else "repeated_gateway_error"
            gap = _gap(row["source"], reason, row["time_ms"])
            gap["first"] = original["source"]
            repeats[key] = gap
            yield gap
        else:
            repeats[key]["count"] += 1


def _job(source, obj):
    fields = _pick(obj, "job_id helper_id asset_id asset_sha256 recipe_id picture_path")
    if (
        not re.fullmatch(r"[a-z0-9][a-z0-9-]{2,62}", obj["job_id"])
        or not re.fullmatch(r"[\w-]+", obj["recipe_id"])
        or not re.fullmatch(r"/p/[A-Za-z0-9][A-Za-z0-9_.-]{0,99}", obj["picture_path"])
        or obj["picture_path"] != "/p/" + obj["asset_id"]
    ):
        raise _Invalid("invalid_job")
    return _record("app", "job", source, **fields)


def _intake_request(source, obj):
    fields = _pick(obj, "start_monotonic method kind job_id sandbox_match status duration_ms")
    return _record("intake", "request", source, _ms(obj["time"]), **fields)


def _snapshot(source, obj):
    if source == "origin-counters.json":
        counters = _pick(obj, "run chunk_size delay folded_ids folded_ids_estimated")
        counters["helpers"] = {
            key: _pick(
                value, "requests bytes_sent completed closed_first closed_client closed_server"
            )
            for key, value in obj["helpers"].items()
        }
        return _record("origin", "snapshot", source, counters=counters)
    if source == "summary.json":
        event, keys = (
            "ledger",
            "job_id ledger_version ledger_digest_matches card_sha256 sandbox errors",
        )
    elif source == "log-settle.json":
        event, keys = "log_settle", "waited reads allow_lines"
    else:
        event, keys = "card", "version recipe_id card_sha256 photo_sha256"
    fields = _pick(obj, keys)
    if not fields:
        raise _Invalid("invalid_record")
    return _record("app", event, source, **fields)


def _order(row):
    anchor, offset = row.pop("_position", (row, 0))
    time = anchor["time_ms"]
    return time is None, time, offset


def collect(attempt: Path, gateway: Path | None = None) -> list[dict]:
    """Put the job first, timed records in stable time order, then untimed snapshots."""
    attempt = Path(attempt)
    (job,) = _read(attempt / "job.json", _job)
    calls = list(_calls(_read(attempt / "transcript.jsonl", _transcript)))
    structured = _read(attempt / "ocsf-events.json", _structured, array=True)
    if gateway:
        gateway = Path(gateway)
        structured.extend(_read(gateway / "gateway-ocsf.jsonl", _structured))
    events = list(_events(structured, _read(attempt / "sandbox-logs.txt", _sandbox)))
    _join(events, calls, job)
    timed = calls + events
    requests = attempt / "intake-requests.json"
    if requests.exists():
        timed.extend(_read(requests, _intake_request, array=True))
    timed.extend(_approvals(_read(attempt / "approvals.jsonl", _approval)))
    if gateway:
        timed.extend(_guards(gateway, events))
    return [
        job,
        *sorted(timed, key=_order),
        *_read(attempt / "intake-cards.json", _snapshot, array=True),
        *_read(attempt / "log-settle.json", _snapshot),
        *_read(attempt / "origin-counters.json", _snapshot),
        *_read(attempt / "summary.json", _snapshot),
    ]
