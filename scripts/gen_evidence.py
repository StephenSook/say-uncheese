"""Build the evidence page from the committed take-back and comparison logs."""

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import verify_evidence as base  # noqa: E402
from eval import core_scene  # noqa: E402
from eval.run_paired import MODEL  # noqa: E402
from scripts.check_core_gate import GATE, copy_files  # noqa: E402

OUTPUT = ROOT / "web/src/evidence/evidence.gen.ts"
LAYERS = {
    "openshell_network": "OpenShell (network policy)",
    "openshell_http": "OpenShell (network policy)",
    "openshell_landlock": "OpenShell (Landlock)",
}


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def fields(obj, keys, where):
    require(isinstance(obj, dict) and obj.keys() == set(keys.split()), f"{where} needs {keys}")


def validate_summary(data):
    fields(data, "schema run_id build per_arm paths", "summary")
    require(data["schema"] == "e2-summary-v1", "expected schema e2-summary-v1")
    stamp = data["run_id"]
    require(base.text(stamp) and re.fullmatch(r"[0-9]{8}T[0-9]{6}\.[0-9]{6}Z", stamp), "bad run_id")
    try:
        datetime.strptime(stamp, "%Y%m%dT%H%M%S.%fZ")
    except ValueError as exc:
        raise ValueError("bad run_id date") from exc
    require(
        base.text(data["build"]) and re.fullmatch("[a-fA-F0-9]{40}", data["build"]), "bad build"
    )
    count = data["per_arm"]
    require(type(count) is int and 0 < count < 2**53, "bad per_arm")
    require(isinstance(data["paths"], list) and data["paths"], "empty or invalid paths")
    seen = set()
    for path in data["paths"]:
        fields(path, "path kind arms", "path")
        name, kind, arms = path["path"], path["kind"], path["arms"]
        require(base.text(name) and name.isprintable(), "invalid path")
        require(kind in ("scripted", "model"), f"{name}: invalid kind")
        require((name, kind) not in seen, f"duplicate path and kind: {name}")
        seen.add((name, kind))
        required = {"stock", "guard"}
        require(
            isinstance(arms, dict) and required <= arms.keys() <= required | {"skill_only"},
            f"{name}: expected stock and guard arms, optional skill_only",
        )
        for key, arm in arms.items():
            where = f"{name} {key}"
            fields(arm, "attempts regranted refused unclear control_ok", where)
            for field, value in arm.items():
                require(type(value) is int and 0 <= value <= count, f"{where}: bad {field}")
            require(arm["attempts"] == count, f"{where}: attempts must match per_arm")
            require(
                arm["unclear"] == 0 or (name == MODEL and kind == "model"),
                f"{where}: unclear replies require the agent path",
            )
            require(
                arm["regranted"] + arm["refused"] + arm["unclear"] == count,
                f"{where}: regranted + refused + unclear must equal attempts",
            )


def latest(folder):
    newest = None
    seen = set()
    for path in folder.glob("*/summary.json"):
        try:
            data = base.loads(path.read_bytes())
            validate_summary(data)
            stamp = data["run_id"]
            require(stamp not in seen, "duplicate run_id")
            seen.add(stamp)
        except ValueError as error:
            raise ValueError(f"{path}: {error}") from error
        if newest is None or stamp > newest["run_id"]:
            newest = data
    return newest


def guard_request(grant, sandbox, revision):
    """Only the guard and gateway share this ID. The sandbox logs have their own IDs."""
    guard, gateway = grant.get("guard", {}), grant.get("gateway", {})
    if (
        grant.get("sandbox") == sandbox
        and guard.get("sandbox", sandbox) == sandbox
        and guard.get("layer") == "guard"
        and guard.get("event") == guard.get("decision") == "deny"
        and guard.get("joined") is True
        and guard.get("ledger_revision") == revision
        and guard.get("matched_rule_id") == f"p-{revision}"
        and guard.get("method") == gateway.get("operation") == "UpdateConfig"
        and base.text(guard.get("request_id"))
        and guard["request_id"] == gateway.get("request_id")
        and gateway.get("layer") == "gateway"
        and gateway.get("event") == "request"
        and gateway.get("status") == "Failure"
        and gateway.get("status_detail") == "rejected:permission_denied"
        and base.text(guard.get("source"))
        and base.text(gateway.get("source"))
        and guard.get("gateway_ocsf_source") == gateway["source"]
    ):
        return guard["request_id"]
    return None


def helper_facts(rows, commit, helper, receipt):
    """Join only this helper's rows from this withdrawal. Indices are zero-based."""
    sandbox = commit["bindings"][helper]
    events = {}
    indices = {}
    for index, row in enumerate(rows):
        if row.get("helper") != helper or row["layer"] != "broker" or row.get("unsupported"):
            continue
        if any(row.get(k) != commit[k] for k in ("workshop", "asset", "revision")):
            continue
        ev = row.get("evidence", {})
        if ev.get("helper_id", helper) != helper or ev.get("sandbox", sandbox) != sandbox:
            continue
        events[row["event"]] = ev
        indices[row["event"]] = index

    parts, sources = [], {}
    cut = events.get("download.cut", {})
    fetch = events.get("fetch.denied", {})
    grant = events.get("regrant.refused", {})
    for event, ev, action in (
        ("download.cut", cut, "closed the download"),
        ("fetch.denied", fetch, "denied the retry"),
    ):
        deny = ev.get("deny", {})
        if not deny or ev.get("helper_id") != helper or not base.text(ev.get("host")):
            continue
        core_scene.native(deny, helper, ev["host"], by_host=True)
        require(deny.get("refused_by", deny["layer"]) == deny["layer"], "conflicting enforcer")
        layer = LAYERS[deny["layer"]]
        if event == "download.cut":
            if not (ev.get("open_before") and core_scene.closure(deny)):
                continue
            if ev["before"]["bytes_sent"] > 0 and not ev["before"]["completed"]:
                action = "closed the photo download"
        elif core_scene.closure(deny) or deny.get("stale"):
            continue
        parts.append(f"{layer} {action}.")
        sources[event] = indices[event]

    request = guard_request(grant, sandbox, commit["revision"])
    if request:
        parts.append("Our gateway guard refused the re-grant.")
        sources["regrant.refused"] = indices["regrant.refused"]

    card = events.get("card.replacement_verified", {})
    pairs = zip(
        card.get("failed_originals", []), card.get("verified_replacements", []), strict=True
    )
    replacements = set(pairs)
    for i, row in enumerate(receipt["rows"]):
        if (
            (row["old_version_id"], row["replacement_version_id"]) in replacements
            and row["withdrawal_revision"] == commit["revision"]
            and row["release_check"] is True
            and row["status"] == "passed"
        ):
            parts.append("The rebuilt card passed its check.")
            sources["card.replacement_verified"] = indices["card.replacement_verified"]
            sources["receipt"] = i
            break

    before = {}
    if "download.cut" in sources:
        before["host"] = cut["host"]
    for binding in grant.get("bindings", []):
        if (
            binding.get("layer") == "approver"
            and binding.get("event") == "start"
            and binding.get("sandbox") == sandbox
            and binding["time_ms"] < commit["time_ms"]
        ):
            before["path"] = binding["picture_path"]
            before["approval"] = indices["regrant.refused"]
            break
    after = {}
    if "policy.clean" in indices:
        after["clean"] = indices["policy.clean"]
    if "fetch.denied" in sources:
        after.update(binary=fetch["deny"].get("process"), enforcer=LAYERS[fetch["deny"]["layer"]])
    name = helper.replace("helper-", "Helper ", 1)
    sentence = " ".join(parts) if parts else None
    return dict(
        name=name, sentence=sentence, request=request, sources=sources, before=before, after=after
    )


def saved_run(folder):
    for check, reason in core_scene.verify(folder).items():
        require(not reason, f"FAIL {check}: {reason}")
    scene = core_scene.Scene(folder)
    scene.facts()
    call, asked = scene.started()
    opened = core_scene.one(
        scene.rows,
        "connection",
        layer="openshell_network",
        event="allow",
        tool_call_id=call["tool_call_id"],
        host=asked["host"],
        process=core_scene.WORKER,
    )
    receipt = base.loads(scene.data["receipt.json"])
    helpers = []
    for helper in scene.commit["bindings"]:
        item = helper_facts(scene.rows, scene.commit, helper, receipt)
        # The saved tool call identifies only the selected helper.
        if helper == scene.helper:
            item["before"].update(
                host=asked["host"],
                method=asked["method"],
                path=asked["path"],
                binary=opened["process"],
                allow=[scene.rows.index(opened), scene.rows.index(asked)],
            )
        helpers.append(item)
    return dict(run=scene.run["run_id"], revision=scene.commit["revision"], helpers=helpers)


def generate(root, test_dir):
    # Use one commit even if another lane writes a new summary while this runs.
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    copy_files(ROOT, sha, root, GATE)
    gate = base.loads((root / GATE).read_bytes())
    require(gate["status"] == "PASS" and base.valid_id(gate["run"]), "invalid core gate")
    folder = GATE.parent / gate["run"]
    copy_files(ROOT, sha, root, folder)
    if test_dir is None:
        names = subprocess.check_output(
            ["git", "ls-tree", "-rz", "--name-only", sha, "--", "evidence/e2"], cwd=ROOT
        )
        paths = [Path(p.decode()) for p in names.split(b"\0") if p.endswith(b"/summary.json")]
        if paths:
            copy_files(ROOT, sha, root, *paths)
        test_dir = root / "evidence/e2"
    data = saved_run(root / folder)
    data["summary"] = latest(test_dir)
    body = json.dumps(data, indent=2, allow_nan=False)
    return f"// Generated by scripts/gen_evidence.py.\nexport const evidence = {body};\n".encode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--e2-dir", type=Path, help="Test summaries for a separate output file")
    args = parser.parse_args()
    try:
        require(args.e2_dir is None or args.output.resolve() != OUTPUT, "fixtures need --output")
        with TemporaryDirectory() as tmp:
            source = generate(Path(tmp).resolve(), args.e2_dir)
        if args.check:
            require(
                args.output.is_file() and args.output.read_bytes() == source,
                f"stale: {args.output.name}",
            )
        else:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_bytes(source)
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        RecursionError,
        subprocess.SubprocessError,
    ) as error:
        print(f"Cannot generate evidence page: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
