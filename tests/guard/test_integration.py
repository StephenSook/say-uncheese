from contextlib import closing
from dataclasses import asdict
from unittest.mock import Mock

import pytest

from services.guard.gen import openshell_pb2 as api
from services.guard.gen import sandbox_pb2 as sb
from services.ledger import Ledger

from .test_guard import BLOCK, SCOPE, approve, chunk, denied, evaluate, network, refused, update

ASSET = "a" * 64
RULE = dict(asdict(BLOCK), binary="")


def test_product_take_back_and_restore(client, state):
    with closing(Ledger(state)) as owner:
        owner.grant(ASSET)
        rev = owner.take_back(ASSET, rules=[RULE, dict(RULE, path="/preview")]).revision
        for path in (BLOCK.path, "/preview"):
            denied(evaluate(client, update(network(path))), f"p-{rev}")
        assert evaluate(client, update(network("/other"))).allowed
        owner.restore(ASSET, rev)
        assert evaluate(client, update(network())).allowed


def test_product_change_and_restore_during_read(client, state, gateway):
    def change():
        with closing(Ledger(state)) as owner:
            rev = owner.take_back(ASSET, rule=RULE).revision
            owner.restore(ASSET, rev)

    with closing(Ledger(state)) as owner:
        owner.grant(ASSET)
    gateway.draft.chunks.append(chunk("a"))
    gateway.on_draft = change
    refused(evaluate(client, approve("a")), "ApproveDraftChunk", "retry")


def test_named_template_with_explicit_policy(client, state):
    request = api.CreateSandboxRequest(
        name="new", workspace_scope=SCOPE, workload_template="stored"
    )
    request.spec.policy.CopyFrom(update(network("/other")).policy)
    assert evaluate(client, request).allowed
    with closing(Ledger(state)) as owner:
        owner.grant(ASSET)
        owner.take_back(ASSET, rule=RULE)
    refused(evaluate(client, request), "CreateSandbox", "template")


def test_explicit_audit_mode(client, state):
    with closing(Ledger(state)) as owner:
        owner.grant(ASSET)
        rev = owner.take_back(ASSET, rule=RULE).revision
    rule = network("/unrelated", method="POST")
    rule.endpoints[0].enforcement = sb.NETWORK_ENFORCEMENT_MODE_AUDIT
    denied(evaluate(client, update(rule)), f"p-{rev}")


def test_client_certificate_pair(monkeypatch):
    from services.guard import guard

    monkeypatch.delenv("WITHDRAWAL_GUARD_TOKEN", raising=False)
    tls, channel = Mock(), Mock()
    monkeypatch.setattr(guard.grpc, "ssl_channel_credentials", tls)
    monkeypatch.setattr(guard.grpc, "secure_channel", channel)
    ca, cert, key = Mock(), Mock(), Mock()
    for pair in [(cert, None), (None, key), (None, None)]:
        with pytest.raises(ValueError):
            guard.reader_channel("localhost:443", ca, *pair)
    channel.assert_not_called()
    guard.reader_channel("localhost:443", ca, cert, key)
    tls.assert_called_once_with(
        root_certificates=ca.read_bytes.return_value,
        private_key=key.read_bytes.return_value,
        certificate_chain=cert.read_bytes.return_value,
    )
    channel.assert_called_once_with("localhost:443", tls.return_value)
