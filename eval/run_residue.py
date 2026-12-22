"""Run the two visits as the worker. Only the parent reads Docker's private layers.

The worker sends container IDs and waits at each visit. The parent records A's
paths before teardown and scans both sets while B is still alive. No worker
supplied filesystem path is opened by the parent.
"""

import json
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path

from services.workshop import residue
from tests.renderer.fixtures import snowman


class Refused(ValueError):
    """A fixed diagnostic safe to show on the VM."""


def require(condition, message):
    if not condition:
        raise Refused(message)


def wait_for_spare(rooms):
    def ready():
        spare = rooms._rooms.get("")
        return spare and spare.boot_result and spare.boot_result.done()

    with rooms._lock:
        require(rooms.config.ready_room and not rooms._warmup_paused(), "Warmup disabled")
        require(rooms._lock.wait_for(ready, timeout=2100), "No ready room")
        rooms._rooms[""].boot_result.result()


def inventory(env, helpers):
    state = env.gateway.state
    require(helpers and set(env.profiles) == set(helpers), "Missing helper")
    roots = {"room": env.root, "state": state}
    for helper in helpers:
        profile = env.profiles[helper].dir
        require(profile.parent == state / "home", "Unexpected profile")
        settings = profile / "openclaw.json"
        require(
            not any(p.is_symlink() for p in (state, profile.parent, profile, settings))
            and settings.is_file(),
            "Missing or linked profile settings",
        )
        roots[helper] = profile
    require(len(set(roots.values())) == len(roots), "Shared profile")
    return roots


def layers(info):
    ids, boxes = info["ids"], info["boxes"]
    require(
        boxes
        and len(ids) == len(set(ids)) == 2 * len(set(boxes)) == 2 * len(boxes)
        and all(re.fullmatch("[0-9a-f]{64}", cid) for cid in ids),
        "Expected one workload and one supervisor per sandbox",
    )
    # Ask for only the two ownership labels and the writable layer.
    template = (
        '[{{json (index .Config.Labels "openshell.ai/sandbox-name")}},'
        '{{json (index .Config.Labels "openshell.ai/isolation-role")}},'
        "{{json .GraphDriver.Data.UpperDir}}]"
    )
    lines = subprocess.check_output(
        ["docker", "inspect", "--type=container", "--format", template, *ids],
        text=True,
        timeout=30,
    )
    roots = {}
    for line in lines.splitlines():
        box, role, upper = json.loads(line)
        require(box in boxes and role in ("sandbox", "supervisor"), "Unexpected container")
        require(upper and Path(upper).is_absolute() and Path(upper).is_dir(), "No UpperDir")
        roots[f"{boxes.index(box)}/{role}"] = Path(upper)
    require(len(roots) == len(set(roots.values())) == len(ids), "Missing or shared layer")
    return roots


def search(picture, roots, removed):
    reports = {}
    clean = bool(roots.keys() - removed)
    scans = residue.scan(picture, roots.values())
    for (label, path), report in zip(roots.items(), scans, strict=True):
        reports[label] = {
            "path": str(path.relative_to("/")),
            "whole_count": len(report["whole"]),
            "block_count": len(report["blocks"]),
            **report,
        }
        if report["missing"] != (label in removed):
            clean = False
        if report["whole"] or report["blocks"] or report["unreadable"]:
            clean = False
    return {"clean": clean, "roots": reports}


def visit(rooms, first, picture):
    rooms.put_picture(first.wid, picture)
    rooms.grant(first.wid)
    cursor = 0
    deadline = time.monotonic() + 1500
    while rooms.receipt(first.wid)["state"] == "granting":
        require(time.monotonic() < deadline, "Card deadline")
        for line in rooms.events(first.wid).stream(cursor, 1):
            event = json.loads(line)
            cursor = event["seq"]
            if event["name"] == "access.requested":
                rooms.approve(first.wid, event["data"]["request"])
    require(first.state == "ready" and first.made == 2 * len(first.expected), "Missing cards")
    require(rooms.take_back(first.wid)["status"] == "complete", "Incomplete take-back")


def snapshot(room):
    roots = inventory(room.env, room.expected)
    gateway = room.env.gateway
    require(len(gateway.sandboxes) == len(room.expected), "Missing sandbox")
    print(json.dumps(dict(ids=gateway.leftover_containers(), boxes=gateway.sandboxes)), flush=True)
    require(sys.stdin.readline() == "continue\n", "Layer inspection failed")
    return roots


def visits(rooms, picture):
    wait_for_spare(rooms)
    a = secrets.token_urlsafe(16)
    deadline = time.monotonic() + 1800
    rooms.create(a, None, remaining=lambda: deadline - time.monotonic())
    first = rooms._room(a)
    visit(rooms, first, picture)
    old = snapshot(first)
    # Advance only A's deadline. The normal cleaner owns all teardown.
    deadline = time.monotonic()
    rooms._expire()
    wait_for_spare(rooms)
    b = secrets.token_urlsafe(16)
    rooms.create(b, None)
    second = rooms._room(b)
    new = snapshot(second)
    require(set(old.values()).isdisjoint(new.values()), "Room path reused")
    require(not second.digest and not second.origin_id and not second.versions, "Used room")

    # The room includes intake and attempts. The state includes the OpenClaw
    # profiles. List each profile but avoid counting its matches twice.
    roots = {"origin": rooms.origin.directory}
    profiles = {}
    for who, paths in (("A", old), ("B", new)):
        for name, path in paths.items():
            if name in ("room", "state"):
                roots[f"{who}/{name}"] = path
            else:
                profiles[f"{who}/{name}"] = str(path.relative_to("/"))
    result = search(picture, roots, removed={"A/state"})
    result["profiles"] = profiles
    result["cards"] = first.made
    for label in ("A/room", "B/room", "B/state"):
        if not result["roots"][label]["files"]:
            result["clean"] = False
    try:
        result["control"] = residue.control(picture, new["room"])
    except (RuntimeError, OSError):
        # Retain the original scan counts even if the control failed.
        result["control"] = None
    require(second.env.healthy() and rooms._room(b) is second, "Lost B during scan")
    return result


def worker():
    from services.worker.__main__ import build_service
    from services.worker.runtime import stop_workshops

    rooms = build_service()
    try:
        result = visits(rooms, snowman())
    finally:
        stop_workshops(rooms)
    print(json.dumps(result), flush=True)


def supervise(command):
    drawing = snowman()
    expected = {"whole": 1, "blocks": len(range(0, len(drawing), residue.BLOCK))}
    with subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as process:
        old = layers(json.loads(process.stdout.readline()))
        print("continue", file=process.stdin, flush=True)
        new = layers(json.loads(process.stdout.readline()))
        require(set(old.values()).isdisjoint(new.values()), "Layer reused")
        paths = {f"A/{key}": path for key, path in old.items()}
        removed = set(paths)
        paths.update({f"B/{key}": path for key, path in new.items()})
        docker = search(drawing, paths, removed)
        print("continue", file=process.stdin, flush=True)
        host = json.loads(process.stdout.readline())
        require(process.wait() == 0, "Worker cleanup failed")
    return {
        "release": Path("RELEASE").read_text().strip(),
        "fixture": "snowman",
        "block_bytes": residue.BLOCK,
        "stride_bytes": 1,
        "paths_relative_to": "/",
        "host": host,
        "docker": docker,
        "passed": host["clean"] and docker["clean"] and host["control"] == expected,
    }


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["worker"]:
            worker()
        else:
            require(sys.argv[1] == "systemd-run", "Use deploy/run_residue.sh")
            report = supervise(sys.argv[1:])
            print(json.dumps(report, indent=2))
            sys.exit(0 if report["passed"] else 1)
    except Exception as exc:
        # No gateway diagnostic, token or payload belongs in the output.
        reason = str(exc) if isinstance(exc, Refused) else type(exc).__name__
        print("Residue job failed:", reason, file=sys.stderr)
        sys.exit(1)
