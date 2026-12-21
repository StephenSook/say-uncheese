"""Build the withdrawal cases and record a fresh Guard.Evaluate verdict for each."""

import argparse
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from google.protobuf.json_format import MessageToDict, ParseDict

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.guard import guard, matching
from services.guard import ledger_adapter as ledger
from services.guard.gen import gateway_interceptor_pb2 as pb
from services.guard.gen import openshell_pb2 as api
from services.guard.gen import sandbox_pb2 as sb
from tests.guard.conftest import Context, Gateway
from tests.guard.test_guard import (
    BLOCK,
    SCOPE,
    approve,
    batch,
    chunk,
    network,
    profile_item,
    update,
)
from tests.guard.test_v3 import attach, create, provider

OUT = Path(__file__).resolve().parents[1] / "tests/guard_diff/vectors.json"
PYTHON = "/usr/bin/python3"
CURL = "/usr/bin/curl"


def guard_verdicts(cases):
    """Use a real locked ledger. Share it only for identical withdrawals."""
    decisions = []
    with TemporaryDirectory() as directory:
        states = {}
        for case in cases:
            w = case["withdrawn"]
            key = (w["host"], w["port"], w["path"], tuple(w["binaries"]))
            if key not in states:
                state = Path(directory) / f"{len(states)}.db"
                for path in w["binaries"] or [None]:
                    rule = ledger.Rule(w["host"], w["port"], "GET", w["path"], path)
                    ledger.change(state, "withdraw", "fixture", rule=rule)
                states[key] = state
            reader = Gateway()
            reader.config.policy.CopyFrom(ParseDict(case["current_policy"], sb.SandboxPolicy()))
            reads = case.get("reads", {})
            if "draft" in reads:
                ParseDict(reads["draft"], reader.draft)
            if "provider" in reads:
                item = ParseDict(reads["provider"], api.ProviderResponse().provider)
                reader.providers[item.metadata.workspace, item.metadata.name] = item
                profile = ParseDict(reads["profile"], api.ProviderProfile())
                reader.profiles[item.profile_workspace, profile.id] = profile
            method = case["write"]["method"]
            evaluation = pb.InterceptorEvaluation(
                service=guard.service_for(method),
                method=method,
                interceptor_name=guard.NAME,
                binding_id=guard.binding_id(method),
            )
            evaluation.validate.proposed_operation.update(case["write"]["request"])
            reply = guard.Guard(states[key], reader, "reference").Evaluate(evaluation, Context())
            decisions.append("allow" if reply.allowed else "deny")
    return decisions


def case(key, why, request, *, current=None, host=BLOCK.host, binaries=(), reads=None, reason=None):
    method = request.DESCRIPTOR.name.removesuffix("Request")
    assert isinstance(request, matching.REQUESTS[method])
    data = {
        "id": key,
        "why": why,
        "current_policy": MessageToDict(current) if current is not None else {},
        "write": {"method": method, "request": MessageToDict(request)},
        "withdrawn": {
            "host": host,
            "port": BLOCK.port,
            "path": BLOCK.path,
            "binaries": list(binaries),
        },
    }
    if reads:
        data["reads"] = {name: MessageToDict(msg) for name, msg in reads.items()}
    if reason:
        data["cannot_check"] = reason
    return data


def grant(*paths, **kwargs):
    rule = network(**kwargs)
    for path in paths:
        rule.binaries.add(path=path)
    return rule


def replacements():
    # The same path and host controls as test_guard, with explicit binary
    # grants so the supervisor can reach the HTTP check.
    selectors = {
        "exact": {},
        "host-glob": {"host": "*.example.test"},
        "recursive-host": {"host": "**.example.test"},
        "host-case": {"host": "MEDIA.Example"},
        "other-host": {"host": "other.example"},
        "other-port": {"port": 8443},
        "post": {"method": "POST"},
        "other-path": {"path": "/albums/70"},
        "path-case": {"path": "/albums/7/Photo"},
        "sibling": {"path": "/albums/8/**"},
        "directory": {"path": "/albums/"},
        "prefix": {"path": "/albums/7"},
        "path-glob": {"path": "/albums/*/photo"},
        "tree": {"path": "/albums/**"},
        "recursive": {"path": "/**/albums/**/photo"},
        "any-path": {"path": "**"},
        "any-method": {"method": "*"},
        "segment": {"path": "/albums/7/*"},
        "nested-path": {"path": "/albums/**/7/photo"},
        "head": {"method": "HEAD"},
    }
    for label, fields in selectors.items():
        host = "media.example.test" if "*" in fields.get("host", "") else BLOCK.host
        why = f"REST {label} on the withdrawn GET"
        for suffix, paths, withdrawn in (
            ("", [CURL], []),
            ("-python", [PYTHON], [PYTHON]),
            ("-other-binary", [CURL], [PYTHON]),
            ("-binary-glob", ["/usr/bin/py*"], [CURL, PYTHON]),
        ):
            rule = grant(*paths, **fields)
            yield case(
                label + suffix,
                f"{why}, grant {paths[0]}, withdraw {withdrawn or 'all'}",
                update(rule),
                host=host,
                binaries=withdrawn,
            )
        # Add a permission to an existing policy without replacing its safe rule.
        request = api.UpdateConfigRequest(sandbox="helper")
        add = request.merge_operations.add().add_rule
        add.rule_name = "album"
        add.rule.CopyFrom(grant(PYTHON, **fields))
        yield case(
            "add-" + label,
            f"Merge {label} beside an unrelated grant",
            request,
            host=host,
            current=update(grant(CURL, host="safe.example")).policy,
        )

    yield case(
        "all-to-python",
        "A withdrawal for all programs includes Python alone",
        update(grant(PYTHON)),
    )
    yield case("binary-glob", "A binary prefix can include Python", update(grant("/usr/bin/py*")))
    yield case(
        "invalid-host-glob",
        "The top-level wildcard from test_guard fails gateway policy validation",
        update(grant(PYTHON, host="*.example")),
        reason=(
            "sandbox policy validation failed; network policy 'album': TLD wildcard "
            "'*.example' is not allowed; use subdomain wildcards like '*.example.com' instead"
        ),
    )
    yield case("no-binary", "Use the unmodified test_guard network fixture", update(network()))
    yield case(
        "global",
        "Replace the global policy",
        api.UpdateConfigRequest(**{"global": True}, policy=update(grant(CURL)).policy),
    )
    yield case(
        "empty",
        "Remove all grants by replacement",
        api.UpdateConfigRequest(sandbox="helper", policy=sb.SandboxPolicy(version=1)),
        current=update(grant(CURL)).policy,
    )
    for label, host, port in (
        ("l4", BLOCK.host, 443),
        ("l4-host", "other.example", 443),
        ("l4-glob", "*.example.test", 443),
        ("l4-port", BLOCK.host, 80),
    ):
        rule = sb.NetworkPolicyRule(name="transport")
        rule.endpoints.add(host=host, port=port)
        rule.binaries.add(path=PYTHON)
        yield case(
            label,
            f"Connection only to {host} on port {port}",
            update(rule),
            host="media.example.test" if "*" in host else BLOCK.host,
        )
    for label, preset in (
        ("read", sb.NETWORK_ACCESS_PRESET_READ_ONLY),
        ("full", sb.NETWORK_ACCESS_PRESET_FULL),
    ):
        rule = grant(PYTHON)
        endpoint = rule.endpoints[0]
        endpoint.ClearField("rules")
        endpoint.access = preset
        yield case(label, f"Expand the {label} access preset", update(rule))
    for label, scope in (("album", "/albums/**"), ("sibling", "/other/**")):
        rule = grant(PYTHON, path="**")
        rule.endpoints[0].path = scope
        yield case("route-" + label, "Endpoint path limits a broad allow rule", update(rule))
    rule = grant(PYTHON, method="POST")
    rule.endpoints[0].enforcement = sb.NETWORK_ENFORCEMENT_MODE_AUDIT
    yield case("audit", "Audit logs a GET outside the POST rule", update(rule))
    rule = grant(PYTHON, port=0)
    rule.endpoints[0].ports.extend([8443, BLOCK.port])
    yield case("ports", "Only the second port matches", update(rule))
    yield case(
        "second-rule",
        "Only the second rule restores GET",
        update(grant(CURL, host="other.example"), grant(PYTHON)),
    )


def deny_cases():
    for label, method, path, why in (
        ("exact", "GET", BLOCK.path, "GET deny also covers HEAD"),
        ("any-method", "*", BLOCK.path, "Block every method on the picture"),
        ("get-head", "GET", BLOCK.path, "GET deny also overrides an explicit HEAD allow"),
        ("segment", "GET", "/albums/?/ph*", "Match within each path segment"),
        ("recursive", "GET", "/albums/**", "Match all descendants"),
        ("zero-directories", "GET", "/albums/**/7/photo", "A middle ** can match no directory"),
        ("preset", "GET", BLOCK.path, "Override read-only access"),
        ("head-only", "HEAD", BLOCK.path, "A HEAD deny leaves GET open"),
        ("query", "GET", BLOCK.path, "Without size both GET and HEAD stay open"),
        ("narrower", "GET", BLOCK.path + "/**", "Deny descendants but leave the picture open"),
        ("other-path", "GET", "/albums/8/photo", "Only deny a different picture"),
        ("prefix", "GET", "/albums/7", "A literal parent does not deny the picture"),
        ("single-star", "GET", "/albums/*", "A single star cannot cross a slash"),
        ("exact-no-slash", "GET", BLOCK.path, "The guard also needs the /photo/ spelling denied"),
    ):
        rule = grant(PYTHON)
        ep = rule.endpoints[0]
        if label == "preset":
            ep.ClearField("rules")
            ep.access = sb.NETWORK_ACCESS_PRESET_READ_ONLY
        elif label == "get-head":
            ep.rules.add(allow=sb.L7Allow(method="HEAD", path=BLOCK.path))
        deny = ep.deny_rules.add(method=method, path=path)
        if label == "query":
            deny.query["size"].glob = "small"
        if label not in ("recursive", "exact-no-slash"):
            # The guard treats /photo and /photo/ as one path, so every case
            # except these two also denies the trailing-slash spelling.
            ep.deny_rules.add(method="GET", path=BLOCK.path + "/")
        yield case("deny-" + label, why, update(rule))


def merges():
    def change():
        return api.UpdateConfigRequest(sandbox="helper", workspace_scope=SCOPE)

    base = update(grant(PYTHON)).policy
    request = change()
    request.merge_operations.add().remove_rule.rule_name = "entry0"
    yield case("remove-rule", "Drop the entire granting rule", request, current=base)
    add = request.merge_operations.add().add_rule
    add.rule_name = "album"
    add.rule.CopyFrom(grant(CURL))
    yield case(
        "merge-add", "Restore GET after removing a rule in the same write", request, current=base
    )
    request = change()
    remove = request.merge_operations.add().remove_endpoint
    remove.host, remove.port = BLOCK.host, BLOCK.port
    yield case("remove-endpoint", "Drop the matching endpoint", request, current=base)
    request = change()
    remove = request.merge_operations.add().remove_binary
    remove.rule_name, remove.binary_path = "entry0", PYTHON
    yield case("remove-binary", "Drop the last allowed binary", request, current=base)
    target = api.L7RuleTarget(rule_name="entry0", host=BLOCK.host, ports=[BLOCK.port])
    target.binaries.add(path=PYTHON)
    request = change()
    append = request.merge_operations.add().add_allow_rules
    append.target.CopyFrom(target)
    append.rules.add(allow=sb.L7Allow(method="GET", path="/albums/**"))
    yield case(
        "merge-allow",
        "Append GET to a POST rule",
        request,
        current=update(grant(PYTHON, method="POST")).policy,
    )
    request = change()
    deny = request.merge_operations.add().add_deny_rules
    deny.target.CopyFrom(target)
    deny.deny_rules.add(method="GET", path=BLOCK.path)
    yield case("merge-deny", "Append a denial of the same GET", request, current=base)


def lifecycle():
    for label, rule in (("grant", grant(PYTHON)), ("safe", grant(PYTHON, path="/safe"))):
        policy = update(rule).policy
        request = create()
        request.spec.policy.CopyFrom(policy)
        yield case("create-" + label, "Use the explicit new sandbox policy", request)
        for verb, cls in (("start", api.StartSandboxRequest), ("resume", api.ResumeSandboxRequest)):
            yield case(
                f"{verb}-{label}",
                f"Reapply stored {label} policy on {verb}",
                cls(name="helper", workspace_scope=SCOPE),
                current=policy,
            )
    metadata = api.UpdateSandboxRequest(
        name="helper", expected_resource_version=1, workspace_scope=SCOPE
    )
    metadata.labels.values["team"] = "photos"
    yield case(
        "metadata",
        "Changing a label preserves the safe policy",
        metadata,
        current=update(grant(CURL, path="/safe")).policy,
    )


def drafts():
    item = chunk("album")
    item.proposed_rule.CopyFrom(grant(PYTHON))
    item.candidate_effective_policy.network_policies.clear()
    item.candidate_effective_policy.network_policies["album"].CopyFrom(item.proposed_rule)
    reads = {"draft": api.GetDraftPolicyResponse(chunks=[item])}
    yield case("approve", "Merge the selected pending rule", approve("album"), reads=reads)
    yield case(
        "batch", "Merge the selected rule through bulk approval", batch("album"), reads=reads
    )
    edit = api.EditDraftChunkRequest(
        sandbox="helper", workspace_scope=SCOPE, chunk_id="album", proposed_rule=item.proposed_rule
    )
    yield case("edit", "Editing a draft leaves the active policy unchanged", edit, reads=reads)
    approved = reads["draft"].chunks[0]
    approved.status, approved.binary = "approved", PYTHON
    undo = api.UndoDraftChunkRequest(sandbox="helper", workspace_scope=SCOPE, chunk_id="album")
    yield case(
        "undo",
        "Undo removes the approved binary",
        undo,
        reads=reads,
        current=item.candidate_effective_policy,
    )
    submit = api.SubmitPolicyAnalysisRequest(
        name="helper", workspace_scope=SCOPE, analysis_mode="agent_authored", proposed_chunks=[item]
    )
    yield case(
        "submit",
        "The gateway may approve a proposal automatically",
        submit,
        reason="need auto-approval settings and prover result",
    )


def providers():
    instance = api.ProviderResponse(provider=provider()).provider
    for label, path in (("route", BLOCK.path), ("safe", "/safe")):
        profile = profile_item("photos", path).profile
        profile.scope = "workspace"
        profile.binaries.add(path=PYTHON)
        reads = {"provider": instance, "profile": profile}
        yield case(
            "provider-" + label, f"Attach a resolved provider for {path}", attach(), reads=reads
        )
    profile = profile_item("photos", BLOCK.path)
    profile.profile.binaries.add(path=PYTHON)
    for request in (
        api.UpdateProviderProfilesRequest(
            workspace_scope=SCOPE, id="photos", profile=profile, expected_resource_version=1
        ),
        api.ImportProviderProfilesRequest(workspace_scope=SCOPE, profiles=[profile]),
    ):
        yield case(
            request.DESCRIPTOR.name.removesuffix("Request"),
            "The profile write does not identify affected sandboxes",
            request,
            reason="need profile catalog and sandbox attachments",
        )
    for cls in (api.CreateProviderRequest, api.UpdateProviderRequest):
        yield case(
            cls.DESCRIPTOR.name.removesuffix("Request"),
            "A provider type needs the profile catalog",
            cls(provider=instance, workspace_scope=SCOPE),
            reason="need provider resolution and sandbox attachments",
        )
    for cls in (
        api.ConfigureProviderRefreshRequest,
        api.RotateProviderCredentialRequest,
        api.DeleteProviderRefreshRequest,
    ):
        request = cls(provider="album", workspace_scope=SCOPE, credential_key="PHOTO")
        if isinstance(request, api.ConfigureProviderRefreshRequest):
            request.strategy = api.PROVIDER_CREDENTIAL_REFRESH_STRATEGY_EXTERNAL
        yield case(
            cls.DESCRIPTOR.name.removesuffix("Request"),
            "A refresh operation refers to external provider state",
            request,
            reason="need provider refresh state and attached profile",
        )


def generate():
    cases = [*replacements(), *deny_cases(), *merges(), *lifecycle(), *drafts(), *providers()]
    for entry, verdict in zip(cases, guard_verdicts(cases), strict=True):
        entry["guard"] = verdict
    return json.dumps(cases, indent=2, sort_keys=True) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    rendered = generate()
    if args.check:
        if not OUT.exists() or OUT.read_text() != rendered:
            raise SystemExit("Stale guard vectors. Run scripts/guard_vectors.py")
        print("Guard vectors match the current guard")
    else:
        OUT.write_text(rendered)


if __name__ == "__main__":
    main()
