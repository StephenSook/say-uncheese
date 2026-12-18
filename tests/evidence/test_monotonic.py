"""Deterministic mutations of every recorded attempt. No random inputs."""

import json
import re
import shutil
from collections import Counter
from copy import deepcopy
from pathlib import Path

import pytest

from services.evidence.collector import collect
from services.evidence.receipts import build_chain, verify

ATTEMPTS = sorted(p.parent for p in (Path(__file__).parent / "fixtures").rglob("job.json"))


def _collect(root):
    records = collect(root, root / "gateway")
    chain = build_chain(records)
    assert verify(chain, chain[-1]["hash"]) is None
    return records


def _joins(records):
    links = Counter()
    for r in records:
        source = r["source"]
        if r.get("gateway_ocsf_source"):
            links[r.get("gateway_source", source), r["gateway_ocsf_source"]] += 1
        if not r.get("joined"):
            continue
        if r["event"] == "call":
            for partner in r["partners"]:
                links[source, r["tool_call_id"], partner] += 1
        else:
            links[
                source,
                r.get("call_source"),
                r.get("tool_call_id"),
                r.get("chunk_id"),
                r.get("proposal_source"),
                r.get("gateway_source"),
                r.get("decision_id"),
            ] += 1
    return links


def _refusals(records):
    fields = "layer event refused_by uid decision_id chunk_id path shown_sha256 decided_by"
    return Counter(
        tuple(r.get(k) for k in fields.split()) + (r.get("refusal", {}).get("field"),)
        for r in records
        if r.get("refused_by")
    )


def _lines(data):
    return "".join(json.dumps(row) + "\n" for row in data)


def _mutations(root, baseline):
    transcript = "transcript.jsonl"
    log = "sandbox-logs.txt"
    array = "ocsf-events.json"
    text = (root / log).read_text()
    calls = [json.loads(line) for line in (root / transcript).read_text().splitlines()]
    events = json.loads((root / array).read_text())
    for event in baseline:
        if not event.get("call_source"):
            continue
        index = int(event["call_source"].split(":")[1]) - 1
        call = deepcopy(calls[index])
        call["created_at"] = event["time_ms"]
        block = call["event"]["message"]["content"][0]
        block.update(id="parallel", arguments={"command": "other"})
        for kind in ("ordinary", "deep", "null"):
            extra = deepcopy(call)
            if kind == "deep":
                extra["extra"] = json.loads("[" * 64 + "0" + "]" * 64)
            if kind == "null":
                extra["event"]["message"]["content"][0]["arguments"] = None
            yield kind, {transcript: _lines([*calls, extra])}, event["source"]

    for path in sorted(root.rglob("*")):
        name = str(path.relative_to(root))
        if path.suffix in (".jsonl", ".log") or name == log:
            content = path.read_text().rstrip("\n") + "\n"
            for line in content.splitlines():
                yield "duplicate " + name, {name: content + line + "\n"}, None
        elif path.suffix == ".json":
            data = json.loads(path.read_text())
            if isinstance(data, list):
                for row in data:
                    yield "duplicate " + name, {name: json.dumps([*data, row])}, None

    for match in re.finditer(r"^\[(\d+)\.(\d{3})\]", text, re.M):
        for delta in (-1, 1):
            sec, ms = divmod(int(match[1]) * 1000 + int(match[2]) + delta, 1000)
            shifted = text[: match.start()] + f"[{sec}.{ms:03}]" + text[match.end() :]
            yield "shift", {log: shifted}, None

    for row in baseline:
        if row["event"] == "REJECTED":
            mirror = {
                "class_name": "Device Config State Change",
                "state": "REJECTED",
                "time": row["time_ms"],
                "unmapped": {k: row[k] for k in ("chunk_id", "actor", "rejection_reason")},
            }
            name = "gateway/gateway-ocsf.jsonl"
            yield (
                "mirror",
                {name: (root / name).read_text().rstrip() + "\n" + _lines([mirror])},
                None,
            )
        if row["event"] != "PROPOSED" or not row["joined"]:
            continue
        chunk = row["chunk_id"]
        original = events[int(row["source"].split(":")[1]) - 1]
        other = json.loads(json.dumps(original).replace(chunk, "other"))
        other["metadata"]["uid"] = "other"
        line = text.splitlines()[int(row["sandbox_source"].split(":")[1]) - 1]
        pair = {
            array: json.dumps([*events, other]),
            log: text + line.replace(chunk, "other") + "\n",
        }
        yield "proposal", pair, row["source"]
        for claim in (chunk, "other"):
            changed = deepcopy(calls)
            result = next(
                r for r in changed if r["event"]["message"].get("toolCallId") == row["tool_call_id"]
            )
            result["event"]["message"]["content"][0]["text"] = f"chunk={claim}\n" * 2
            yield "claims", pair | {transcript: _lines(changed)}, row["source"]


@pytest.mark.parametrize("fixture", ATTEMPTS)
def test_monotonic(tmp_path, fixture):
    root = shutil.copytree(fixture, tmp_path / "attempt")
    gateway = root / "gateway"
    (gateway / "gateway.log.txt").rename(gateway / "gateway.log")
    baseline = _collect(root)
    joins, refusals = _joins(baseline), _refusals(baseline)
    assert joins and refusals
    seen = set()
    failures = []
    for kind, changes, blocked in _mutations(root, baseline):
        seen.add(kind)
        saved = {name: (root / name).read_bytes() for name in changes}
        for name, value in changes.items():
            (root / name).write_text(value)
        records = _collect(root)
        if not _joins(records) <= joins or not _refusals(records) <= refusals:
            failures.append((kind, "new or moved"))
        if blocked and any(r["source"] == blocked and r.get("joined") for r in records):
            failures.append((kind, blocked))
        for name, content in saved.items():
            (root / name).write_bytes(content)
    assert {"ordinary", "deep", "null", "shift", "mirror", "proposal", "claims"} <= seen
    assert "duplicate sandbox-logs.txt" in seen and "duplicate ocsf-events.json" in seen
    assert not failures
