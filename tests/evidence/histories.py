"""Write what OpenShell would save for events whose true times we know, then judge it.

The record of an event has its true time. The log line has the time of writing, which is the
same or later. So a verdict can be checked against what really happened.
"""

import json
from dataclasses import dataclass

from services.evidence import facts
from services.evidence.collector import WORKER, collect
from tests.evidence.test_facts import CUT, FETCH, HASH, HOST, JOB, LOAD_MS, PATH, SHORT

OTHER = "f" * 64
STALE = (
    "L7 tunnel closed before inspection because policy changed: policy generation is stale "
    "[captured_generation:4 current_generation:5]"
)
PROGRAM = {"process": {"name": WORKER, "pid": 9}}


@dataclass(frozen=True)
class Event:
    """`at` and `late` are ms. The withdrawal's load is at 0. `late` None is a lost line."""

    kind: str
    at: int
    late: int | None = 0


def _both(event, uid):
    """The structured record of an event, and the text of its log line."""
    load = event.kind in ("load", "next")
    record = {"time": LOAD_MS + event.at, "metadata": {"uid": f"uid-{uid}"}}
    if load:
        tag = HASH if event.kind == "load" else OTHER
        text = f"Policy reloaded successfully [policy_hash:{tag}]"
        record |= {"class_name": "Device Config State Change", "state": "LOADED"}
        return record | {"message": text, "unmapped": {"policy_hash": tag}}, (
            f"CONFIG:LOADED [INFO] {text} [hash:{tag}]"
        )
    record |= {"class_name": "Network Activity", "dst_endpoint": {"domain": HOST, "port": 443}}
    if event.kind == "stale":
        return record | {"action": "Denied", "message": STALE}, (
            f"NET:OPEN [MED] DENIED {HOST}:443 [policy:- engine:opa] [reason:{STALE}]"
        )
    if event.kind == "deny":
        text = f"Transparent TCP denied before relay: endpoint {HOST}:443 is not allowed"
        return record | {"action": "Denied", "message": text, "actor": PROGRAM}, (
            f"NET:OPEN [MED] DENIED {WORKER}(9) -> {HOST}:443 [policy:- engine:opa] "
            "[reason:transparent_tcp_policy_denied]"
        )
    if event.kind == "connect":
        text = f"CONNECT_L7 allowed {HOST}:443"
        return record | {"action": "Allowed", "message": text, "actor": PROGRAM}, (
            f"NET:OPEN [INFO] ALLOWED {WORKER}(9) -> {HOST}:443 [policy:picture engine:opa]"
        )
    assert event.kind == "get"
    url = {"scheme": "https", "hostname": HOST, "path": PATH, "port": 443}
    record |= {
        "class_name": "HTTP Activity",
        "action": "Allowed",
        "message": f"L7_REQUEST allow GET {HOST}:443{PATH} reason=",
        "http_request": {"http_method": "GET", "url": url},
    }
    return record, (
        f"HTTP:GET [INFO] ALLOWED GET https://{HOST}:443{PATH} [policy:picture engine:l7]"
    )


def judge(folder, events, end):
    """The two verdicts on one open download that ended at `end`."""
    records, lines = [], []
    for uid, event in enumerate(events):
        record, text = _both(event, uid)
        records.append(record)
        if event.late is not None:
            lines.append((LOAD_MS + event.at + event.late, uid, text))
    records.sort(key=lambda r: r["time"])
    (folder / "job.json").write_text(json.dumps(JOB))
    (folder / "ocsf-events.json").write_text(json.dumps(records))
    (folder / "sandbox-logs.txt").write_text(
        "\n".join(
            f"[{ms // 1000}.{ms % 1000:03}] [sandbox] [OCSF ] [ocsf] {text}"
            for ms, _, text in sorted(lines)
        )
    )
    rows = collect(folder)
    after = SHORT | {"closed_ms": LOAD_MS + end}
    return (
        facts.cut(rows, **(CUT | {"after": after})).status,
        facts.fetch(rows, **FETCH).status,
    )


def truth(events, end):
    """Whether the download was cut, and whether a new fetch was refused, by the true times."""
    last = min((e.at for e in events if e.kind == "next" and e.at >= 0), default=10**9)
    stale = [e.at for e in events if e.kind == "stale" and 0 <= e.at <= last]
    cut = len(stale) == 1 and 0 < stale[0] < last and end >= stale[0]
    refused = any(e.kind == "deny" and 0 < e.at < last for e in events)
    allowed = any(e.kind in ("connect", "get") and e.at >= 0 for e in events)
    return cut, refused and not allowed


def random_history(rnd, max_late):
    """One load with a few requests around it, all close together, and lines that come late."""
    span = rnd.choice([6, 12, 30, 60])

    def late():
        if rnd.random() < 0.06:
            return None
        return rnd.choice([0, 0, 1, rnd.randint(0, max_late), rnd.randint(0, max_late)])

    events = [Event("load", 0, late())]
    for _ in range(rnd.randint(1, 5)):
        kind = rnd.choice(["stale", "stale", "deny", "deny", "connect", "get"])
        events.append(Event(kind, rnd.randint(-span, span), late()))
    if rnd.random() < 0.25:
        events.append(Event("next", rnd.randint(1, span + 5), late()))
    if rnd.random() < 0.1:
        events.append(Event("next", rnd.randint(-span, -1), late()))
    return events, rnd.randint(1, span + 40)
