from dataclasses import replace

import pytest

from services.guard import ledger_adapter as ledger
from services.guard.gen import openshell_pb2 as api
from services.guard.gen import sandbox_pb2 as sb

from .test_guard import BLOCK, approve, batch, chunk, denied, evaluate, network, refused, update


@pytest.fixture
def withdrawal(state):
    return ledger.change(state, "withdraw", "test", rule=BLOCK)["id"]


@pytest.mark.parametrize(
    "pattern", ["/a%2Fb", "/a/../b", "/a//b", "/a\\b", "/a/./b", "/a/b/.", "/./a"]
)
@pytest.mark.parametrize("layer", ["endpoint", "allow"])
def test_ambiguous_paths_refused_before_disjoint_host(client, withdrawal, pattern, layer):
    rule = network(host="other.example")
    endpoint = rule.endpoints[0]
    if layer == "endpoint":
        endpoint.path = pattern
    else:
        endpoint.rules[0].allow.path = pattern
    refused(evaluate(client, update(rule)), "UpdateConfig", "cannot inspect")


@pytest.mark.parametrize("host", ["media.example:443", "x%20.invalid", "media.example.."])
def test_ambiguous_host(client, withdrawal, host):
    refused(evaluate(client, update(network(host=host))), "UpdateConfig", "cannot inspect")


@pytest.mark.parametrize(
    "withdrawn_host,host",
    [
        ("xn--bcher-kva.example", "BÜCHER.example."),
        ("bücher.example.", "XN--BCHER-KVA.EXAMPLE"),
        ("api.xn--bcher-kva.example", "*.bücher.example"),
    ],
)
def test_idna_hosts(client, state, withdrawn_host, host):
    key = ledger.change(state, "withdraw", "test", rule=replace(BLOCK, host=withdrawn_host))["id"]
    denied(evaluate(client, update(network(host=host))), key)
    assert evaluate(client, update(network(host="other.example"))).allowed


@pytest.mark.parametrize(
    "path,pattern",
    [
        (BLOCK.path, BLOCK.path + "/"),
        (BLOCK.path + "/", BLOCK.path),
        (BLOCK.path, BLOCK.path + "/*"),
    ],
)
def test_trailing_slash_overlaps(client, state, path, pattern):
    key = ledger.change(state, "withdraw", "test", rule=replace(BLOCK, path=path))["id"]
    denied(evaluate(client, update(network(pattern))), key)


@pytest.fixture
def named(state):
    rule = replace(BLOCK, binary="/bin/view")
    return ledger.change(state, "withdraw", "test", rule=rule)["id"]


def test_add_rule_cannot_rely_on_binary(client, named):
    rule = network()
    rule.binaries.add(path="/bin/other")
    # Another binary never proves a miss (ancestor matching, links), even inline.
    denied(evaluate(client, update(rule)), named)
    op = api.UpdateConfigRequest(sandbox="helper")
    op.merge_operations.add().add_rule.rule.CopyFrom(rule)
    denied(evaluate(client, op), named)


def test_add_allow_rules_cannot_rely_on_binary(client, named):
    op = api.UpdateConfigRequest(sandbox="helper")
    add = op.merge_operations.add().add_allow_rules
    add.target.CopyFrom(api.L7RuleTarget(rule_name="album", host=BLOCK.host, ports=[443]))
    add.target.binaries.add(path="/bin/other")
    add.rules.add(allow=sb.L7Allow(method="GET", path=BLOCK.path))
    denied(evaluate(client, op), named)


@pytest.mark.parametrize("bulk", [False, True])
@pytest.mark.parametrize("candidate_only", [False, True])
def test_draft_binary_cannot_exempt_shared_rule(client, gateway, named, bulk, candidate_only):
    first = chunk("a", "/other")
    first.proposed_rule.binaries.add(path="/bin/view")
    second = chunk("b")
    assert first.rule_name == second.rule_name
    if candidate_only:
        second.proposed_rule.CopyFrom(network("/other"))
    second.proposed_rule.binaries.add(path="/bin/other")
    second.candidate_effective_policy.network_policies["entry0"].binaries.add(path="/bin/other")
    gateway.draft.chunks.extend([first, second])
    denied(evaluate(client, batch("a", "b") if bulk else approve("b")), named)
