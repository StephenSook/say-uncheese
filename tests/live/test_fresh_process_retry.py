"""OS09. Retry the same GET from a fresh process after the policy load."""

import time

import pytest
import yaml

from services.card_intake.server import IntakeApp
from tests.live.gateway_fixture import (
    ASSET,
    BASE,
    PICTURE,
    REPO,
    evidence,
    gateway,
    intake,
    observation,
)
from tests.renderer.fixtures import snowman

pytestmark = pytest.mark.live
LOCAL = PICTURE | {"host": "host.openshell.internal", "port": 8092}
URL = f"http://{LOCAL['host']}:{LOCAL['port']}{LOCAL['path']}"


class Picture(IntakeApp):
    hits = 0

    def __call__(self, environ, start_response):
        if environ["REQUEST_METHOD"] != "GET" or environ["PATH_INFO"] != LOCAL["path"]:
            start_response("404 Not Found", [])
            return []
        self.hits += 1
        data = snowman()
        start_response(
            "200 OK", [("Content-Type", "image/png"), ("Content-Length", str(len(data)))]
        )
        return [data]


def identity(event):
    process = event.get("actor", {}).get("process", {})
    pid = process.get("pid")
    start = process.get("created_time", process.get("start_time"))
    assert type(pid) is int and pid > 0, "CANNOT identify the process without the OCSF actor PID"
    assert type(start) is int and start > 0, (
        "CANNOT verify process start. OpenShell must emit the actor's creation time with its PID."
    )
    return pid, start


def attempt(client, name, expected):
    gw = client.gw
    offset = len(gw.supervisor_ocsf_events(name))
    result = gw.exec(name, "/usr/bin/python3.12", "/sandbox/fetch_probe.py", URL)
    assert result.returncode == 0
    end = time.monotonic() + 5
    while True:
        rows = [
            event
            for event in gw.supervisor_ocsf_events(name)[offset:]
            if event.get("class_name") == "Network Activity"
            and event.get("dst_endpoint", {}).get("domain") == LOCAL["host"]
            and event["dst_endpoint"].get("port") == LOCAL["port"]
        ]
        if rows or time.monotonic() >= end:
            break
        time.sleep(0.1)
    ok = f"{URL} STATUS 200" in result.stdout
    for row in rows:
        client.record("network", ok=ok, **observation(row))
    assert rows and {row["action"] for row in rows} == {expected}
    assert ok == (expected == "Allowed")
    return rows


def test_fresh_process_retry(tmp_path):
    name = "su-retry"
    with evidence("test_fresh_process_retry") as record, gateway(tmp_path, record) as client:
        # Use the smoke probe against this runner only. No public origin is needed.
        policy = yaml.safe_load(BASE.read_text())
        smoke = yaml.safe_load((REPO / "policy/smoke.yaml").read_text())
        rule = smoke["network_policies"]["smoke_allowed"]
        rule["name"] = "picture"
        (ep,) = rule["endpoints"]
        ep.update(host=LOCAL["host"], port=LOCAL["port"])
        ep["rules"][0]["allow"]["path"] = LOCAL["path"]
        policy["network_policies"]["picture"] = rule
        source = tmp_path / "picture.yaml"
        source.write_text(yaml.safe_dump(policy))
        client.ledger.grant(ASSET)
        client.create(name, source)
        client.read(name, LOCAL, present=True)
        client.gw.upload(name, REPO / "tests/e2e/fetch_probe.py", "/sandbox/fetch_probe.py")
        with intake(Picture(tmp_path), LOCAL["port"]) as origin:
            before = attempt(client, name, "Allowed")
            assert origin.hits == 1
            client.withdraw(LOCAL)
            client.cut(name, LOCAL)
            after = attempt(client, name, "Denied")
            assert origin.hits == 1
        (old,) = {identity(row) for row in before}
        (new,) = {identity(row) for row in after}
        assert new[0] != old[0] and new[1] > old[1]
