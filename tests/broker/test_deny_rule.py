"""The exact replacement must also pass the guard's readback check."""

from copy import deepcopy
from pathlib import Path

import pytest
import yaml
from google.protobuf.json_format import ParseDict

from services.broker.takeback import still_granted
from services.evidence.collector import WORKER
from services.guard import matching
from services.guard.gen import sandbox_pb2 as sb
from services.guard.ledger_adapter import Rule

BASE = yaml.safe_load(Path("policy/helper.base.yaml").read_bytes())
HOST = "pictures.example.test"
FIRST = "/p/A_" + "x" * 20
SECOND = "/p/b-" + "Y" * 98


def rule(path):
    return dict(host=HOST, port=443, method="GET", path=path)


@pytest.mark.parametrize("paths", [[FIRST], [FIRST, SECOND]])
def test_replacement(paths):
    from services.broker.deny_rule import replacement_policy

    base = deepcopy(BASE)
    rules = [rule(p) for p in paths]
    data = replacement_policy(base, HOST, WORKER, rules)
    assert isinstance(data, bytes)
    assert data == replacement_policy(base, HOST, WORKER, [*reversed(rules), rules[0]])
    result = yaml.safe_load(data)
    picture = result["network_policies"].pop("picture")
    assert result == base == BASE
    assert picture == {
        "name": "picture",
        "binaries": [{"path": WORKER}],
        "endpoints": [
            dict(
                host=HOST,
                port=443,
                protocol="rest",
                enforcement="enforce",
                rules=[{"allow": dict(method="GET", path=p)} for p in paths],
                deny_rules=[dict(method="GET", path=p + s) for p in paths for s in ("", "/")],
            )
        ],
    }
    policy = sb.SandboxPolicy(version=1)
    for name, entry in (result["network_policies"] | {"picture": picture}).items():
        for endpoint in entry["endpoints"]:
            assert endpoint["enforcement"] == "enforce"
            endpoint["enforcement"] = sb.NETWORK_ENFORCEMENT_MODE_ENFORCE
        ParseDict(entry, policy.network_policies[name])
    for row in rules:
        for entry in policy.network_policies.values():
            for ep, _ in matching.rule_endpoints(entry):
                assert not matching.matches(ep, Rule(**row))
        assert still_granted(policy, row) == []
    del policy.network_policies["picture"].endpoints[0].deny_rules[1]
    assert still_granted(policy, rules[0]) == ["picture"]


@pytest.mark.parametrize(
    "path",
    [
        FIRST[:-1],
        SECOND + "a",
        FIRST + "/",
        FIRST + "*",
        FIRST + "\n",
        "/p/-" + "a" * 22,
        "/other/" + FIRST[3:],
        FIRST + "é",
        None,
    ],
)
def test_invalid_id(path):
    from services.broker.deny_rule import replacement_policy

    with pytest.raises(ValueError, match="path"):
        replacement_policy(BASE, HOST, WORKER, [rule(SECOND), rule(path)])


def test_invalid_inputs():
    from services.broker.deny_rule import replacement_policy

    rules = [rule(FIRST)]
    for field, base, host, worker, rows in [
        ("base", None, HOST, WORKER, rules),
        ("network_policies", {"network_policies": []}, HOST, WORKER, rules),
        ("picture", {"network_policies": {"picture": {}}}, HOST, WORKER, rules),
        ("host", BASE, "*.test", WORKER, rules),
        ("worker", BASE, HOST, "worker", rules),
        ("rules", BASE, HOST, WORKER, []),
        ("rules", BASE, HOST, WORKER, None),
        ("host", BASE, "other.example", WORKER, rules),
        ("port", BASE, HOST, WORKER, [rule(FIRST) | {"port": 80}]),
        ("method", BASE, HOST, WORKER, [rule(FIRST) | {"method": "POST"}]),
        ("binary", BASE, HOST, WORKER, [rule(FIRST) | {"binary": "/bin/other"}]),
    ]:
        with pytest.raises(ValueError, match=field):
            replacement_policy(base, host, worker, rows)
