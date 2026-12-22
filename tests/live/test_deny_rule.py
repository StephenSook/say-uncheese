"""Prove the shipped replacement and exercise the deny in the local egress fixture."""

import http.client
import json
import subprocess
from contextlib import closing

import pytest
import yaml

from services.broker.gateway import default_prefix
from services.evidence import facts
from services.evidence.collector import WORKER, collect
from tests.egress import check, harness
from tests.egress.test_egress import origin

pytestmark = pytest.mark.live
HOST = "pictures.34-139-149-224.sslip.io"
PATH = "/p/fixture_000000000000000000000000"
JOB = harness.ROOT / "tests/evidence/fixtures/job.json"


def replacement(host, worker):
    from services.broker.deny_rule import replacement_policy

    rule = dict(host=host, port=443, method="GET", path=PATH)
    return replacement_policy(yaml.safe_load(harness.BASE.read_bytes()), host, worker, [rule])


def test_prover(tmp_path):
    def prove(data, code, result):
        candidate = tmp_path / "candidate.yaml"
        candidate.write_bytes(data)
        run = subprocess.run(
            [
                default_prefix() / "bin/openshell-prover",
                "check",
                candidate,
                "--boundary",
                harness.ROOT / "policy/boundary/no-photo.yaml",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=60,
        )
        print(run.stdout)
        assert run.returncode == code, run.stdout
        assert f"result: {result}" in run.stdout.splitlines()
        return run.stdout.splitlines()

    data = replacement(HOST, WORKER)
    prove(data, 0, "within_boundary")
    wider = yaml.safe_load(data)
    (endpoint,) = wider["network_policies"]["picture"]["endpoints"]
    endpoint["rules"][0]["allow"]["path"] = "/p/**"
    lines = prove(yaml.safe_dump(wider).encode(), 1, "exceeds_boundary")
    (witness,) = [line for line in lines if line.startswith("counterexample: network ")]
    fields = dict(item.split("=", 1) for item in witness.split()[2:])
    assert fields["host"] == f"{HOST}:443" and fields["method"] == "GET"
    assert fields["path"].startswith("/p/") and fields["path"] not in (PATH, PATH + "/")


def host_control(report, port):
    # Use the fixture's loopback address directly, keeping the sandbox's HTTP authority.
    # OpenShell v0.1.12 crates/openshell-driver-docker/src/tests.rs:3477-3490.
    try:
        with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=6)) as conn:
            conn.request("GET", PATH, headers={"Host": f"{check.HOST}:{port}"})
            response = conn.getresponse()
            report["host"] = response.status
            assert response.status == 200
            if response.read(len(check.PICTURE) + 1) != check.PICTURE:
                raise AssertionError("host GET did not return the fixture picture")
    except (OSError, http.client.HTTPException) as exc:
        report["host"] = {"error": type(exc).__name__}
        raise


def test_sandbox_denies_get(tmp_path):
    # This harness runs Python against a local HTTP origin on a temporary port.
    policy = yaml.safe_load(replacement(check.HOST, harness.PYTHON))
    with harness.record("-deny-rule") as report, origin() as port:
        policy["network_policies"]["picture"]["endpoints"][0]["port"] = port
        candidate = tmp_path / "fixture.yaml"
        candidate.write_text(yaml.safe_dump(policy))
        source = f"""
import http.client, json
conn = http.client.HTTPConnection({check.HOST!r}, {port}, timeout=6)
conn.request("GET", {PATH!r})
print(json.dumps(conn.getresponse().status))
conn.close()
"""
        report["host"] = None
        harness.sandbox(report, "su-deny-rule", source, candidate, raw=True)
        host_control(report, port)
        assert report["sandbox"] == 403
        (denial,) = [
            row
            for row in report["openshell"]
            if row["class"] == "HTTP Activity"
            and row["host"] == check.HOST
            and row["port"] == port
            and row["method"] == "GET"
            and row["path"] == PATH
        ]
        assert denial["action"] == "Denied" and "blocked by deny rule" in denial["message"]

        # Read OpenShell's real output with the parser the take-back fact uses, built the
        # way live_facts._sandbox_snapshot builds it, so a log format the fact cannot read
        # fails here rather than in the live take-back.
        raw = report["raw"]
        assert set(raw) == {"logs", "events"}, raw
        folder = tmp_path / "collected"
        folder.mkdir()
        (folder / "job.json").write_bytes(JOB.read_bytes())
        (folder / "ocsf-events.json").write_text(json.dumps(raw["events"]))
        channel = [line for line in raw["logs"].split("\n") if "[OCSF" in line]
        assert channel, "no OCSF lines in the sandbox log"
        (folder / "sandbox-logs.txt").write_text("\n".join(channel))
        rows = collect(folder, folder / "gateway")
        # The fetch fact gives no verdict beside an unread line that may name the host.
        assert not facts._log_gap(rows, check.HOST), facts._log_gap(rows, check.HOST)
        here = [r for r in rows if r.get("host") == check.HOST and r.get("port") == port]
        requests = [r for r in here if r["layer"] == facts.HTTP and r.get("path") == PATH]
        assert requests, here
        for row in requests:
            assert row["event"] == "deny" and row.get("method") == "GET", row
            assert row.get("policy_name") == "picture", row
            assert not row.get("unjoined_reason", "").startswith("mirror conflict"), row
        opened = [r for r in here if r["layer"] == facts.NETWORK and r["event"] == "allow"]
        assert opened and all(r.get("policy_name") == "picture" for r in opened), opened
        assert any(r.get("inspected") is True for r in opened), opened
