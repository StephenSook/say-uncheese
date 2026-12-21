"""A deny must cover the whole withdrawal on the endpoint that grants it."""

from dataclasses import replace

import pytest

from services.guard import ledger_adapter as ledger
from services.guard import matching
from services.guard.gen import openshell_pb2 as api
from services.guard.gen import sandbox_pb2 as sb

from .test_guard import BLOCK, denied, evaluate, network


def endpoint(method="GET", path=BLOCK.path, *, slash=True, **selectors):
    ep = network().endpoints[0]
    ep.deny_rules.add(method=method, path=path, **selectors)
    if slash:
        # The guard treats /photo and /photo/ as one path (covers() strips the
        # slash), so a deny must cover both spellings.
        ep.deny_rules.add(method="GET", path=BLOCK.path + "/")
    return ep


@pytest.mark.parametrize("method", ["GET", "get", "*"])
@pytest.mark.parametrize(
    "path",
    [
        BLOCK.path,
        "**",
        "/albums/*/photo",
        "/albums/?/ph*",
        "/albums/**",
        "/**/photo",
        "/albums/**/7/photo",
        "/albums/**/**/photo",
    ],
)
def test_deny_covers_get_and_head(method, path):
    ep = endpoint(method, path)
    ep.rules.add(allow=sb.L7Allow(method="HEAD", path="**"))
    assert not matching.matches(ep, BLOCK)
    ep.ClearField("deny_rules")
    assert matching.matches(ep, BLOCK)


@pytest.mark.parametrize(
    "preset",
    [
        0,
        sb.NETWORK_ACCESS_PRESET_READ_ONLY,
        sb.NETWORK_ACCESS_PRESET_READ_WRITE,
        sb.NETWORK_ACCESS_PRESET_FULL,
    ],
)
def test_deny_overrides_broad_allow_or_preset(preset):
    ep = endpoint()
    ep.ClearField("rules")
    if preset:
        ep.access = preset
    else:
        ep.rules.add(allow=sb.L7Allow(method="*", path="**"))
    assert not matching.matches(ep, BLOCK)
    ep.deny_rules[0].method = "HEAD"
    assert matching.matches(ep, BLOCK)


@pytest.mark.parametrize("method", ["", "POST", "HEAD", " GET ", "G*"])
def test_partial_or_uncertain_method(method):
    ep = endpoint(method)
    assert matching.matches(ep, BLOCK)
    ep.deny_rules.add(method="GET", path=BLOCK.path)
    assert not matching.matches(ep, BLOCK)


@pytest.mark.parametrize(
    "path",
    [
        "",
        "/albums/7",
        "/albums/*",
        "/albums/7/Photo",
        "/albums/8/**",
        BLOCK.path + "/",
        BLOCK.path + "/**",
        BLOCK.path + "/detail",
        "/al**/photo",
    ],
)
def test_deny_is_not_a_directory_prefix_or_a_different_path(path):
    ep = endpoint(path=path)
    assert matching.matches(ep, BLOCK)
    ep.deny_rules[0].path = BLOCK.path
    assert not matching.matches(ep, BLOCK)


@pytest.mark.parametrize("rule_path", [BLOCK.path, BLOCK.path + "/"])
def test_deny_must_cover_both_slash_spellings(rule_path):
    rule = replace(BLOCK, path=rule_path)
    ep = endpoint(slash=False)
    ep.rules[0].allow.path = "**"
    assert matching.matches(ep, rule)
    ep.deny_rules[0].path = BLOCK.path + "/"
    assert matching.matches(ep, rule)
    ep.deny_rules.add(method="GET", path=BLOCK.path)
    assert not matching.matches(ep, rule)
    del ep.deny_rules[:]
    ep.deny_rules.add(method="*", path=BLOCK.path)
    ep.deny_rules.add(method="GET", path=BLOCK.path + "/**")
    assert not matching.matches(ep, rule)


@pytest.mark.parametrize("path", ["**", "/albums/**", "/**"])
def test_recursive_deny_covers_both_spellings_alone(path):
    ep = endpoint(path=path, slash=False)
    assert not matching.matches(ep, BLOCK)


def test_path_parameters():
    ep = endpoint()
    ep.rules[0].allow.path = "**"
    # OpenShell strips path parameters before matching by default.
    ep.deny_rules[0].path = BLOCK.path + ";size=small"
    assert matching.matches(ep, replace(BLOCK, path=ep.deny_rules[0].path))


@pytest.mark.parametrize(
    "selector",
    [
        {"query": {"size": sb.L7QueryMatcher(glob="*")}},
        {"query": {"size": sb.L7QueryMatcher(any=["small", "large"])}},
        {"command": "SELECT"},
        {"operation_type": "query"},
        {"operation_name": "photo"},
        {"fields": ["photo"]},
        {"params": {"name": sb.L7QueryMatcher(glob="*")}},
    ],
)
def test_conditional_deny_cannot_combine_with_partial_deny(selector):
    ep = endpoint(**selector)
    ep.deny_rules.add(method="HEAD", path=BLOCK.path)
    assert matching.matches(ep, BLOCK)
    ep.deny_rules[0].ClearField(next(iter(selector)))
    assert not matching.matches(ep, BLOCK)


@pytest.mark.parametrize(
    "field,value",
    [
        ("protocol", "tcp"),
        ("protocol", ""),
        ("enforcement", sb.NETWORK_ENFORCEMENT_MODE_AUDIT),
        ("enforcement", sb.NETWORK_ENFORCEMENT_MODE_UNSPECIFIED),
        ("tls", sb.NETWORK_TLS_MODE_SKIP),
        ("access", 999),
    ],
)
def test_only_inspected_rest_can_prove_denial(field, value):
    ep = endpoint()
    assert not matching.matches(ep, BLOCK)
    setattr(ep, field, value)
    assert matching.matches(ep, BLOCK)


def test_missing_allow_and_access_is_not_a_valid_deny_policy():
    ep = endpoint()
    assert not matching.matches(ep, BLOCK)
    ep.ClearField("rules")
    assert matching.matches(ep, BLOCK)


@pytest.mark.parametrize("part", ["[", "]", "{", "}", "\\", "%", "/", ".", ".."])
def test_check_deny_paths_before_disjoint_host(part):
    ep = endpoint(path=f"/albums/{part}/photo")
    ep.host = "other.example"
    with pytest.raises(matching.CannotInspect, match="paths"):
        matching.matches(ep, BLOCK)


@pytest.mark.parametrize(
    "field,value",
    [
        ("allow_encoded_slash", True),
        ("allow_uninspected_credentials", True),
        ("graphql_max_body_bytes", 1),
    ],
)
def test_unmodelled_endpoint_field_keeps_the_grant(field, value):
    # allow_encoded_slash lets /albums%2F7%2Fphoto past an exact deny, and the
    # picture server's WSGI PATH_INFO decodes it back to the picture path.
    ep = endpoint()
    ep.rules[0].allow.path = "**"
    assert not matching.matches(ep, BLOCK)
    setattr(ep, field, value)
    assert matching.matches(ep, BLOCK)


@pytest.mark.parametrize("nested", [False, True])
def test_unknown_field_keeps_the_grant(nested):
    unknown = b"\xc0\x3e\x01"  # field 1000, varint 1: not in this schema
    ep = endpoint()
    assert not matching.matches(ep, BLOCK)
    if nested:
        raw = ep.deny_rules[0].SerializeToString() + unknown
        ep.deny_rules[0].CopyFrom(sb.L7DenyRule.FromString(raw))
    else:
        ep = sb.NetworkEndpoint.FromString(ep.SerializeToString() + unknown)
    assert matching.matches(ep, BLOCK)


MERGED_FLAGS = [
    "allow_encoded_slash",
    "websocket_credential_rewrite",
    "request_body_credential_rewrite",
    "allow_uninspected_credentials",
]


@pytest.mark.parametrize("flag", MERGED_FLAGS)
def test_unmodelled_setting_on_the_withdrawn_host_is_a_grant(flag):
    # OpenShell's add_rule merges an endpoint into the existing one for the
    # same host and port and ORs these settings in (merge.rs:1667-1673), so a
    # harmless-looking allow can switch them on for an endpoint the guard
    # accepted only because its deny covered the picture.
    ep = network(path="/albums/8/**").endpoints[0]
    assert not matching.matches(ep, BLOCK, matching.Merged())
    setattr(ep, flag, True)
    assert matching.matches(ep, BLOCK)
    assert matching.matches(ep, BLOCK, matching.Merged())
    # A later merge can fold another port's endpoint into the picture port,
    # so for a merge the setting counts on every port of the withdrawn host.
    ep.port = 8443
    assert matching.matches(ep, BLOCK, matching.Merged())
    assert not matching.matches(ep, BLOCK)
    ep.host = "other.example"
    assert not matching.matches(ep, BLOCK, matching.Merged())


def test_an_endpoint_spanning_the_picture_port_and_another_is_a_grant():
    # add_rule folds an endpoint into any stored one on the same host and path
    # that shares a port and unions their ports (merge.rs:2064-2075, 1597), so
    # [443, 8443] can carry a stored 8443 allow onto the picture port.
    ep = network(path="/albums/8/**").endpoints[0]
    assert not matching.matches(ep, BLOCK, matching.Merged())
    ep.ports.extend([BLOCK.port, 8443])
    assert matching.matches(ep, BLOCK, matching.Merged())
    # A full replacement does not fold endpoints (merge.rs:2311-2316).
    assert not matching.matches(ep, BLOCK)
    del ep.ports[:]
    ep.ports.append(8443)
    ep.port = 8443
    assert not matching.matches(ep, BLOCK, matching.Merged())


@pytest.mark.parametrize("risky", ["allow_encoded_slash", "fold"])
def test_two_step_merge_through_another_port_is_refused(client, state, risky):
    withdrawn = ledger.change(state, "withdraw", "owner choice", rule=BLOCK)["id"]
    first = api.UpdateConfigRequest(sandbox="helper")
    other = network(path="**", port=8443)
    if risky == "allow_encoded_slash":
        other.endpoints[0].allow_encoded_slash = True
    first.merge_operations.add().add_rule.rule.CopyFrom(other)
    second = api.UpdateConfigRequest(sandbox="helper")
    bridge = network(path="/albums/8/**")
    bridge.endpoints[0].ports.extend([BLOCK.port, 8443])
    second.merge_operations.add().add_rule.rule.CopyFrom(bridge)
    if risky == "allow_encoded_slash":
        denied(evaluate(client, first), withdrawn)
    else:
        # A plain allow on another port is not the withdrawn rule.
        assert evaluate(client, first).allowed
        denied(evaluate(client, second), withdrawn)


@pytest.mark.parametrize("flag", MERGED_FLAGS)
def test_merge_cannot_add_a_setting_to_the_withdrawn_endpoint(client, state, flag):
    withdrawn = ledger.change(state, "withdraw", "owner choice", rule=BLOCK)["id"]
    op = api.UpdateConfigRequest(sandbox="helper")
    rule = network(path="/albums/8/**")
    op.merge_operations.add().add_rule.rule.CopyFrom(rule)
    assert evaluate(client, op).allowed
    setattr(op.merge_operations[0].add_rule.rule.endpoints[0], flag, True)
    denied(evaluate(client, op), withdrawn)


def test_advisor_marker_is_modelled():
    # advisor_proposed merges with AND (merge.rs:1674-1678): a merge can only
    # clear it, and it only removes exact-host SSRF trust. Advisor drafts set it.
    ep = network(path="/albums/8/**").endpoints[0]
    ep.advisor_proposed = True
    assert not matching.matches(ep, BLOCK)
    ep = endpoint()
    ep.advisor_proposed = True
    assert not matching.matches(ep, BLOCK)
