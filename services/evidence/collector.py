"""Collect one broker attempt. Source suffixes count lines or array entries from one."""

import json
import re
from collections import Counter, defaultdict, deque
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit

from services.broker.gateway import ocsf_records

POLICY = {"PROPOSED", "APPROVED", "REJECTED", "LOADED"}
NETWORK = "openshell_network"
HTTP = "openshell_http"
CONFIG = "openshell_policy"


def _read(path: Path):
    return json.loads(path.read_bytes()) if path.exists() else None


def _lines(path: Path):
    if path.exists():
        for i, line in enumerate(ocsf_records(path.read_bytes().decode()), 1):
            if line.strip():
                yield f"{path.name}:{i}", line


def _rows(path: Path):
    for source, line in _lines(path):
        yield source, json.loads(line)


def _ms(iso: str) -> int:
    return int(datetime.fromisoformat(iso).timestamp() * 1000)


def _record(layer, event, source, time_ms=None, **details):
    row = dict(details, layer=layer, event=event, source=source, time_ms=time_ms)
    if event in {"deny", "REJECTED", "declined"} or event.endswith("_refused"):
        row["refused_by"] = layer
    return row


def _calls(attempt):
    pending = {}
    for source, row in _rows(attempt / "transcript.jsonl"):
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
            gap = next((flag for flag in flags if row.get(flag)), "unreadable")
            yield _record("agent", "gap", source, row.get("created_at"), gap=gap, joined=False)
            continue
        msg = row["event"].get("message", {})
        session = row.get("session_id")
        if msg.get("role") == "assistant":
            for block in msg["content"]:
                if block["type"] != "toolCall":
                    continue
                call = _record(
                    "agent",
                    "call",
                    source,
                    row["created_at"],
                    tool_call_id=block["id"],
                    tool=block["name"],
                    command=block.get("arguments", {}).get("command"),
                    result=None,
                    joined=False,
                    partners=[],
                )
                pending[session, block["id"]] = call
                yield call
        elif msg.get("role") == "toolResult":
            key = msg["toolCallId"]
            call = pending.pop((session, key), None)
            if call is None:
                call = _record(
                    "agent",
                    "result",
                    source,
                    row["created_at"],
                    tool_call_id=key,
                    joined=False,
                    partners=[],
                )
                yield call
            call.update(
                result="\n".join(b["text"] for b in msg["content"] if b["type"] == "text"),
                result_source=source,
                end_ms=row["created_at"],
                exit_code=msg.get("details", {}).get("exitCode"),
            )


def _join(events, calls, job):
    """The access result names its chunk. Never search the rejection reason for it.

    Card commands repeat and have no shared call id or PID with OpenShell.
    Infer only within a single complete make-card window for this job and
    only for the worker or an expected HTTP path. Leave DNS and ties open.
    """
    job_id = job["job_id"]
    paths = {job["picture_path"], f"/intake/{job_id}", f"/intake/{job_id}/plan"}
    command = re.compile(rf"\bmake_card\.py\s+--job\s+{re.escape(job_id)}(?:\s|$)")
    windows = [
        c
        for c in calls
        if c.get("tool") == "exec" and "end_ms" in c and command.search(c["command"] or "")
    ]
    for event in events:
        event["joined"] = False
        if event["layer"] == CONFIG:
            chunk = event.get("chunk_id")
            if not chunk:
                continue
            matches = [
                c
                for c in calls
                if "ask_access.py" in (c.get("command") or "")
                and f"chunk={chunk}" in (c["result"] or "").split("\n")
            ]
            rule = "chunk_id"
        elif event.get("process", "").endswith("/card-worker") or event.get("path") in paths:
            matches = [c for c in windows if c["time_ms"] <= event["time_ms"] <= c["end_ms"]]
            rule = "unique_window"
        else:
            continue
        if len(matches) == 1:
            call = matches[0]
            call["joined"] = True
            call["partners"].append(event["source"])
            event.update(
                joined=True,
                join_rule=rule,
                tool_call_id=call["tool_call_id"],
                call_source=call["source"],
            )


def _structured(source, obj):
    kind = obj["class_name"]
    extra = obj.get("unmapped", {})
    fields = {"message": obj.get("message"), "uid": obj.get("metadata", {}).get("uid")}
    if kind == "Device Config State Change":
        action = obj.get("state", "").upper()
        if action not in POLICY:
            return None
        layer = CONFIG
        fields.update(chunk_id=extra.get("chunk_id"), policy_hash=extra.get("policy_hash"))
    elif kind in {"Network Activity", "HTTP Activity"}:
        action = {"Allowed": "allow", "Denied": "deny"}.get(obj.get("action"))
        if not action:
            return None
        dst = obj.get("dst_endpoint", {})
        fields.update(host=dst.get("domain"), port=dst.get("port"))
        if kind == "Network Activity":
            layer = NETWORK
            actor = obj.get("actor", {}).get("process", {})
            fields.update(process=actor.get("name", ""), pid=actor.get("pid"))
        else:
            if extra.get("http_event_kind", "decision") != "decision":
                return None
            layer = HTTP
            request = obj["http_request"]
            fields.update(method=request["http_method"], path=request["url"]["path"])
    else:
        return None
    return _record(layer, action, source, obj["time"], **fields)


_LOG = re.compile(
    r"^\[(\d+)\.(\d{3})\] \[(sandbox|gateway)\] \[OCSF *\] \[ocsf\] "
    r"(NET|HTTP|CONFIG):(\w+) \[\w+\] (.*)$"
)


def _sandbox(attempt):
    for source, line in _lines(attempt / "sandbox-logs.txt"):
        if not (match := _LOG.match(line)):
            continue
        sec, ms, origin, kind, action, text = match.groups()
        time = int(sec) * 1000 + int(ms)
        if kind == "CONFIG" and action in POLICY:
            chunk = re.search(r"\b(?:draft chunk |chunk_id:|chunk:)([\w-]+)", text)
            yield _record(
                CONFIG,
                action,
                source,
                time,
                message=text,
                origin=origin,
                chunk_id=chunk[1] if chunk else None,
            )
        elif kind in {"NET", "HTTP"} and text.startswith(("ALLOWED ", "DENIED ")):
            decision = "allow" if text.startswith("ALLOWED ") else "deny"
            if kind == "NET":
                process = re.search(r"(\S+)\((\d+)\) -> ", text)
                address = text.split(" -> ")[-1].removeprefix("DENIED ").split()[0]
                endpoint = urlsplit("//" + address)
                yield _record(
                    NETWORK,
                    decision,
                    source,
                    time,
                    message=text,
                    host=endpoint.hostname,
                    port=endpoint.port,
                    process=process[1] if process else "",
                    pid=int(process[2]) if process else None,
                )
            else:
                url = urlsplit(text.split()[2])
                yield _record(
                    HTTP,
                    decision,
                    source,
                    time,
                    message=text,
                    method=action,
                    host=url.hostname,
                    port=url.port or (443 if url.scheme == "https" else 80),
                    path=url.path,
                )


def _events(attempt, gateway_rows):
    events = []
    for i, obj in enumerate(_read(attempt / "ocsf-events.json") or [], 1):
        if event := _structured(f"ocsf-events.json:{i}", obj):
            events.append(event)
    for source, obj in gateway_rows:
        if event := _structured(source, obj):
            events.append(event)

    # The text log also carries gateway policy decisions missing from the
    # supervisor feed. Pair mirrored rows once, allowing for ms rounding.
    fields = ("layer", "event", "host", "port", "pid", "method", "path", "chunk_id")

    def signature(row):
        return tuple(row.get(k) for k in fields)

    mirrors = defaultdict(deque)
    for event in events:
        mirrors[signature(event), event["time_ms"]].append(event)
    for row in _sandbox(attempt):
        for delta in (0, -1, 1):
            key = signature(row), row["time_ms"] + delta
            if mirrors.get(key):
                mirrors[key].popleft()["sandbox_source"] = row["source"]
                break
        else:
            events.append(row)
    return events


def _guards(gateway, gateway_rows):
    requests = {
        obj["metadata"]["correlation_uid"]: (source, obj["status"])
        for source, obj in gateway_rows
        if obj["class_name"] == "API Activity" and obj["metadata"].get("correlation_uid")
    }
    logs = []
    for source, line in _lines(gateway / "gateway.log"):
        prefix, sep, payload = line.partition(" log_annotations=")
        if not sep or "interceptor=withdrawal-guard " not in prefix:
            continue
        annotation = json.loads(payload)
        row = _record(
            "guard",
            annotation["decision"],
            source,
            _ms(prefix.split()[0]),
            decision_id=annotation.get("decision_id"),
            joined=False,
        )
        if request := re.search(r'\brequest_id="([^"]+)"', prefix):
            row["request_id"] = request[1]
            if request[1] in requests:
                row["gateway_ocsf_source"], row["gateway_status"] = requests[request[1]]
        logs.append(row)

    decisions = list(_rows(gateway / "decisions.jsonl"))
    counts = Counter(obj.get("decision_id") for _, obj in decisions)
    for source, obj in decisions:
        key = obj.get("decision_id")
        row = _record("guard", obj["decision"], source, _ms(obj["time"]), joined=False, **obj)
        matches = [log for log in logs if log["decision_id"] == key]
        if key and counts[key] == len(matches) == 1 and matches[0]["event"] == obj["decision"]:
            log = matches[0]
            logs.remove(log)
            row.update(joined=True, join_rule="decision_id", gateway_source=log["source"])
            for field in ("request_id", "gateway_status", "gateway_ocsf_source"):
                if field in log:
                    row[field] = log[field]
        yield row
    yield from logs


def _snapshots(attempt):
    for i, card in enumerate(_read(attempt / "intake-cards.json") or [], 1):
        yield _record(
            "app",
            "card",
            f"intake-cards.json:{i}",
            **{k: v for k, v in card.items() if k != "path"},
        )
    if settle := _read(attempt / "log-settle.json"):
        yield _record("app", "log_settle", "log-settle.json", **settle)
    counters = _read(attempt / "origin-counters.json")
    if counters is not None:
        yield _record("origin", "snapshot", "origin-counters.json", counters=counters)
    # Only the broker summary reports the ledger comparison. Never infer it from intake.
    if summary := _read(attempt / "summary.json"):
        fields = ("job_id", "ledger_version", "ledger_digest_matches", "card_sha256")
        yield _record("app", "ledger", "summary.json", **{k: summary.get(k) for k in fields})


def collect(attempt: Path, gateway: Path | None = None) -> list[dict]:
    """Put the job first, timed records in stable time order, then untimed snapshots."""
    attempt = Path(attempt)
    job = json.loads((attempt / "job.json").read_bytes())
    job.pop("session_key", None)
    calls = list(_calls(attempt))
    gateway_rows = list(_rows(Path(gateway) / "gateway-ocsf.jsonl")) if gateway else []
    events = _events(attempt, gateway_rows)
    _join(events, calls, job)
    timed = calls + events
    for source, obj in _rows(attempt / "approvals.jsonl"):
        obj.setdefault("decided_by", None)
        obj.setdefault("shown_sha256", None)
        timed.append(_record("approver", obj.pop("event"), source, _ms(obj["time"]), **obj))
    if gateway:
        timed.extend(_guards(Path(gateway), gateway_rows))
        diagnostic = Path(gateway) / "guard.log"
        if diagnostic.exists() and (data := diagnostic.read_bytes()):
            timed.append(
                _record("guard", "diagnostic", diagnostic.name, sha256=sha256(data).hexdigest())
            )
    timed.sort(key=lambda r: (r["time_ms"] is None, r["time_ms"]))
    return [_record("app", "job", "job.json", **job), *timed, *_snapshots(attempt)]
