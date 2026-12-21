"""Inspect typed proposals. Only policy grant fields participate in matching."""

from fnmatch import fnmatchcase
from time import monotonic

import grpc
from google.protobuf.json_format import MessageToDict, ParseDict, ParseError

from services.ledger.withdrawn_rules import dns_name

from .gen import openshell_pb2 as api
from .gen import sandbox_pb2 as sandbox
from .ledger_adapter import InvalidRule

PROVIDER_WRITES = {
    "AttachSandboxProvider": api.AttachSandboxProviderRequest,
    "CreateProvider": api.CreateProviderRequest,
    "UpdateProvider": api.UpdateProviderRequest,
    "ConfigureProviderRefresh": api.ConfigureProviderRefreshRequest,
    "RotateProviderCredential": api.RotateProviderCredentialRequest,
    "DeleteProviderRefresh": api.DeleteProviderRefreshRequest,
}
REQUESTS = {
    "UpdateConfig": api.UpdateConfigRequest,
    "CreateSandbox": api.CreateSandboxRequest,
    "UpdateSandbox": api.UpdateSandboxRequest,
    "StartSandbox": api.StartSandboxRequest,
    "ResumeSandbox": api.ResumeSandboxRequest,
    "SubmitPolicyAnalysis": api.SubmitPolicyAnalysisRequest,
    "ApproveDraftChunk": api.ApproveDraftChunkRequest,
    "ApproveAllDraftChunks": api.ApproveAllDraftChunksRequest,
    "EditDraftChunk": api.EditDraftChunkRequest,
    "UndoDraftChunk": api.UndoDraftChunkRequest,
    "UpdateProviderProfiles": api.UpdateProviderProfilesRequest,
    "ImportProviderProfiles": api.ImportProviderProfilesRequest,
    **PROVIDER_WRITES,
}

READ_TIMEOUT = 0.35
DRAFT_FIX = (
    "enable GetDraftPolicy with config:read, refresh the draft and select "
    "explicit chunk IDs with current review tokens"
)


class CannotInspect(Exception):
    pass


class Reads:
    """All gateway lookups for one evaluation share a single time budget."""

    def __init__(self, reader):
        self.reader = reader
        self.deadline = monotonic() + READ_TIMEOUT

    def get(self, method, query, fix):
        call = getattr(self.reader, method, None)
        remaining = self.deadline - monotonic()
        if not callable(call) or remaining <= 0:
            raise CannotInspect(fix)
        try:
            response = call(query, timeout=remaining)
        except grpc.RpcError:
            raise CannotInspect(fix) from None
        if response is None or monotonic() >= self.deadline:
            raise CannotInspect(fix)
        return response


def endpoint_ports(endpoint):
    """Every port either field names. The gateway stores both on real drafts."""
    return {*endpoint.ports, *([endpoint.port] if endpoint.port else [])}


def checked_host(endpoint):
    """Check every path before treating a host or port as disjoint."""
    ports = endpoint_ports(endpoint)
    if not endpoint.host.strip().strip(".") or not ports or not all(1 <= p <= 65535 for p in ports):
        raise CannotInspect("supply a host and valid ports for every endpoint")
    try:
        host = dns_name(endpoint.host.strip())
    except ValueError:
        raise CannotInspect("supply a valid DNS name") from None
    if any(c in host for c in "[]{}\\%:/") or not host or host.endswith("."):
        raise CannotInspect("use a host without a port or scheme")
    for path in (
        endpoint.path,
        *(item.allow.path for item in endpoint.rules),
        *(item.path for item in endpoint.deny_rules),
    ):
        if any(c in path for c in "[]{}\\%") or "//" in path or {".", ".."} & set(path.split("/")):
            raise CannotInspect("use literal paths or star globs without %, // or dot segments")
    return host


def covers(pattern, path):
    path = path.removesuffix("/")
    pattern = pattern.removesuffix("/")
    if not pattern or fnmatchcase(path, pattern) or fnmatchcase(path + "/", pattern):
        return True
    if "**" not in pattern:
        # A directory prefix stops at a path component boundary.
        return path.startswith(pattern + "/")
    return _segment_match(pattern, path)


def _segment_match(pattern, path, *, deny=False):
    # OpenShell 0.1.12, sandbox-policy.rego:819-832 and containment.rs:2193-2225.
    # A middle ** can consume zero directories. A final /** still needs its
    # preceding slash. Keep the looser allow check for possible overlaps.
    # Track reachable positions instead of enumerating glob combinations.
    parts = path.split("/")
    positions = {0}
    for segment in pattern.split("/"):
        if segment == "**":
            first = min(positions)
            if deny and first == len(parts):
                return False
            positions = range(first, len(parts) + 1)
        else:
            positions = {
                i + 1 for i in positions if i < len(parts) and fnmatchcase(parts[i], segment)
            }
        if not positions:
            return False
    return len(parts) in positions


# Endpoint fields whose effect on request matching this module models. Any
# other field (allow_encoded_slash changes which spellings reach the upstream,
# for one) means a deny cannot prove the picture is blocked.
_DENY_PROOF_FIELDS = frozenset(
    {
        "host",
        "port",
        "ports",
        "protocol",
        "tls",
        "enforcement",
        "access",
        "rules",
        "deny_rules",
        "path",
        "allowed_ips",
        # Merges with AND (merge.rs:1674-1678) and only removes exact-host
        # SSRF trust. Every advisor draft sets it (services/broker/grants.py:26).
        "advisor_proposed",
    }
)


def _only_modelled_fields(endpoint):
    if any(field.name not in _DENY_PROOF_FIELDS for field, _ in endpoint.ListFields()):
        return False
    # Fields from a newer schema survive parsing as unknown fields, at any
    # depth. A dict round trip drops them, so the bytes differ.
    try:
        clean = ParseDict(
            MessageToDict(endpoint, preserving_proto_field_name=True), type(endpoint)()
        )
    except ParseError:
        return False
    return clean.SerializeToString(deterministic=True) == endpoint.SerializeToString(
        deterministic=True
    )


def _denies_withdrawal(endpoint, rule):
    # The ledger stores literal GET paths. OpenShell strips path parameters
    # before matching, so don't infer coverage from their wire spelling.
    if rule.method != "GET" or ";" in rule.path:
        return False
    if not _only_modelled_fields(endpoint):
        return False
    # Enforced REST requires exactly one base allow set, rules or a known preset.
    if endpoint.access not in sandbox.NetworkAccessPreset.values():
        return False
    if bool(endpoint.access) == bool(endpoint.rules):
        return False
    # covers() treats /photo and /photo/ as one path on the allow side, so a
    # deny proves the withdrawal only when it blocks both spellings.
    base = rule.path.removesuffix("/")
    spellings = {base, base + "/"} if base else {rule.path}
    blocked = set()
    for deny in endpoint.deny_rules:
        # Both sides use method_matches (sandbox-policy.rego:341,567,805-817).
        # GET covers HEAD too. Whitespace is significant.
        if deny.method.upper() not in ("GET", "*"):
            continue
        # Only an unconditional matcher can exclude every query and selector.
        if deny != sandbox.L7DenyRule(method=deny.method, path=deny.path):
            continue
        blocked.update(s for s in spellings if _segment_match(deny.path, s, deny=True))
    return blocked == spellings


class Merged(tuple):
    """Binaries of an endpoint that OpenShell folds into the stored policy.

    UpdateConfig merge operations change stored endpoints the guard cannot
    read. Draft approvals carry OpenShell's own candidate_effective_policy,
    and full replacements do not fold endpoints (merge.rs:2311-2316).
    """


def matches(endpoint, rule, binaries=(), *, host=None):
    if host is None:
        host = checked_host(endpoint)
    # Binaries never prove a miss. OpenShell may match a binary through the
    # process ancestor chain (DenialSummary.ancestors), and links can alias one
    # executable, so a grant to another binary on the withdrawn endpoint is
    # treated as overlapping. This costs availability only. `binaries` is kept
    # for callers and future use.
    merged = isinstance(binaries, Merged)
    del binaries
    # A star may span more DNS labels than OpenShell allows. Overlap is safer
    # than missing a recursive wildcard.
    if not fnmatchcase(rule.host, host):
        return False
    # OpenShell's add_rule folds an endpoint into any stored one on the same
    # host and path that shares a port, unions their ports and ORs settings
    # such as allow_encoded_slash in (merge.rs:1597, 1667-1673, 2064-2075).
    # The guard cannot see the stored endpoint, so a setting it does not model
    # is a grant whatever this endpoint's own allow paths say: on every port
    # of the withdrawn host for a merge, on the picture port otherwise.
    unmodelled = not _only_modelled_fields(endpoint)
    if merged and unmodelled:
        return True
    ports = endpoint_ports(endpoint)
    if rule.port not in ports:
        return False
    # A merged endpoint that spans the picture port and another port can carry
    # a stored allow from the other port onto the picture port.
    if unmodelled or (merged and len(ports) > 1):
        return True
    if (
        endpoint.protocol != "rest"
        or endpoint.tls != sandbox.NETWORK_TLS_MODE_UNSPECIFIED
        or endpoint.enforcement != sandbox.NETWORK_ENFORCEMENT_MODE_ENFORCE
    ):
        return True
    if not covers(endpoint.path, rule.path):
        return False
    if endpoint.deny_rules and _denies_withdrawal(endpoint, rule):
        return False
    if endpoint.access == sandbox.NETWORK_ACCESS_PRESET_READ_ONLY:
        return rule.method.upper() in ("GET", "HEAD", "OPTIONS")
    if endpoint.access or not endpoint.rules:
        return True
    for item in endpoint.rules:
        verb = item.allow.method.strip().upper()
        if (not verb or not verb.isalpha() or verb == rule.method.upper()) and covers(
            item.allow.path, rule.path
        ):
            return True
    return False


def rule_endpoints(rule):
    if not rule.endpoints:
        raise CannotInspect("supply the proposed rule with explicit endpoints")
    for endpoint in rule.endpoints:
        yield endpoint, ()


def policy_endpoints(policy):
    if (
        policy.HasField("cedar_policy")
        or policy.provider_credential_rules
        or policy.endpoint_settings
        or policy.network_middlewares
    ):
        raise CannotInspect("supply an explicit network policy without Cedar or middleware")
    for network in policy.network_policies.values():
        yield from rule_endpoints(network)


def update_endpoints(request):
    if not (request.HasField("policy") or request.merge_operations or request.setting_key.strip()):
        raise CannotInspect("supply a policy, merge operation or setting")
    if request.setting_key.strip() == "policy":
        raise CannotInspect(
            "replace the global policy explicitly instead of exposing stored grants"
        )
    yield from policy_endpoints(request.policy)
    for merge in request.merge_operations:
        kind = merge.WhichOneof("operation")
        if kind == "add_rule":
            for endpoint, binaries in rule_endpoints(merge.add_rule.rule):
                yield endpoint, Merged(binaries)
        elif kind == "add_allow_rules":
            add = merge.add_allow_rules
            if not add.rules:
                raise CannotInspect("supply explicit allow rules")
            endpoint = sandbox.NetworkEndpoint(
                host=add.target.host,
                ports=add.target.ports,
                path=add.target.path,
                protocol="rest",
                enforcement=sandbox.NETWORK_ENFORCEMENT_MODE_ENFORCE,
                rules=add.rules,
            )
            yield endpoint, Merged()
        elif kind not in ("remove_endpoint", "remove_rule", "remove_binary", "add_deny_rules"):
            raise CannotInspect("submit a supported merge operation")


def draft_endpoints(method, request, reader):
    bulk = method == "ApproveAllDraftChunks"
    refs = request.approvals if bulk else [request]
    # An empty list means all pending at commit time, an unpinned set.
    if (
        not refs
        or not request.sandbox
        or not request.workspace_scope.workspace
        or len({ref.chunk_id for ref in refs}) != len(refs)
        or any(not ref.chunk_id or not ref.review_token for ref in refs)
    ):
        raise CannotInspect(DRAFT_FIX)
    query = api.GetDraftPolicyRequest(
        sandbox=request.sandbox, workspace_scope=request.workspace_scope
    )
    response = reader.get("GetDraftPolicy", query, DRAFT_FIX)
    by_id = {}
    for chunk in response.chunks:
        if not chunk.id or chunk.id in by_id:
            raise CannotInspect(DRAFT_FIX)
        by_id[chunk.id] = chunk
    for ref in refs:
        chunk = by_id.get(ref.chunk_id)
        if (
            chunk is None
            or chunk.status not in (("pending",) if bulk else ("pending", "rejected"))
            or chunk.review_token != ref.review_token
            or chunk.application_error
            or not chunk.candidate_effective_policy.network_policies
        ):
            raise CannotInspect(DRAFT_FIX)
        yield from rule_endpoints(chunk.proposed_rule)
        yield from policy_endpoints(chunk.candidate_effective_policy)


def lifecycle_endpoints(request, reader, *, probe=None):
    fix = "enable GetSandboxConfig with config:read and verify the stored sandbox policy"
    name = request.name
    creating = isinstance(request, api.CreateSandboxRequest)
    if creating:
        name = probe
        fix = "configure --policy-probe with a readable existing sandbox in this workspace"
    if not name or not request.workspace_scope.workspace:
        raise CannotInspect(fix)
    query = sandbox.GetSandboxConfigRequest(name=name, workspace_scope=request.workspace_scope)
    config = reader.get("GetSandboxConfig", query, fix)
    if (
        config.configuration_error
        or (config.workspace and config.workspace != request.workspace_scope.workspace)
        or (config.global_policy_version and config.policy_source != sandbox.POLICY_SOURCE_GLOBAL)
        or not config.configuration_admitted
        or not config.HasField("policy")
    ):
        raise CannotInspect(fix)
    # A named sandbox reports the same gateway-global override. Its own
    # sandbox-local policy is unrelated to the proposed sandbox.
    if creating and config.policy_source == sandbox.POLICY_SOURCE_SANDBOX:
        return
    if config.policy_source not in (
        sandbox.POLICY_SOURCE_GLOBAL,
        sandbox.POLICY_SOURCE_SANDBOX,
    ):
        raise CannotInspect(fix)
    yield from policy_endpoints(config.policy)


PROVIDER_FIX = (
    "enable GetProvider and GetProviderProfile with provider:read. "
    "Supply providers with explicit profile endpoints or defer this change"
)


def provider_endpoints(reader, scope, name, proposed=None):
    """Resolve named instances in the request workspace, then the exact profile."""
    workspace = scope.workspace
    if not workspace.strip() or not name.strip():
        raise CannotInspect(PROVIDER_FIX)
    if proposed is not None and proposed.metadata.workspace not in ("", workspace):
        raise CannotInspect(PROVIDER_FIX)
    if proposed is None or not proposed.type:
        query = api.GetProviderRequest(workspace_scope=scope, name=name)
        provider = reader.get("GetProvider", query, PROVIDER_FIX).provider
        if provider.metadata.name != name or provider.metadata.workspace not in ("", workspace):
            raise CannotInspect(PROVIDER_FIX)
        if (
            proposed is not None
            and proposed.profile_workspace
            and proposed.profile_workspace != provider.profile_workspace
        ):
            raise CannotInspect(PROVIDER_FIX)
    else:
        provider = proposed

    if not provider.type.strip() or provider.profile_workspace not in ("", workspace):
        raise CannotInspect(PROVIDER_FIX)
    query = api.GetProviderProfileRequest(id=provider.type)
    # Platform profiles require an absent selector, even in a named workspace.
    expected_scope = "platform"
    if provider.profile_workspace:
        query.workspace_scope.CopyFrom(scope)
        expected_scope = "workspace"
    profile = reader.get("GetProviderProfile", query, PROVIDER_FIX).profile
    if profile.id != provider.type or profile.scope not in ("", expected_scope):
        raise CannotInspect(PROVIDER_FIX)
    # An endpointless profile may rely on credential_binding in other policies.
    if not profile.endpoints:
        raise CannotInspect(PROVIDER_FIX)
    yield from rule_endpoints(profile)


def operation_endpoints(method, request, reader, policy_probe):
    if method == "UpdateConfig":
        yield from update_endpoints(request)
    elif method == "CreateSandbox":
        if request.workload_template:
            raise CannotInspect("remove the workload template and supply an explicit policy")
        yield from policy_endpoints(request.spec.policy)
        if not request.spec.HasField("policy"):
            raise CannotInspect("supply an explicit sandbox policy")
        yield from lifecycle_endpoints(request, reader, probe=policy_probe)
        for name in request.spec.providers:
            yield from provider_endpoints(reader, request.workspace_scope, name)
    elif method == "UpdateSandbox":
        if any(request.HasField(k) for k in ("command", "environment", "image")) or not (
            request.HasField("labels") or request.HasField("annotations")
        ):
            raise CannotInspect(
                "submit only labels or annotations, without a workload change or resume"
            )
    elif method in ("StartSandbox", "ResumeSandbox"):
        yield from lifecycle_endpoints(request, reader)
    elif method == "SubmitPolicyAnalysis":
        for chunk in request.proposed_chunks:
            yield from rule_endpoints(chunk.proposed_rule)
            if chunk.HasField("candidate_effective_policy"):
                yield from policy_endpoints(chunk.candidate_effective_policy)
    elif method == "EditDraftChunk":
        yield from rule_endpoints(request.proposed_rule)
    elif method in ("ApproveDraftChunk", "ApproveAllDraftChunks"):
        yield from draft_endpoints(method, request, reader)
    elif method in ("UpdateProviderProfiles", "ImportProviderProfiles"):
        items = request.profiles if method == "ImportProviderProfiles" else [request.profile]
        if not items:
            raise CannotInspect("supply at least one complete profile")
        for item in items:
            if not item.profile.id.strip():
                raise CannotInspect("include each profile with its ID and endpoint list")
            if method == "UpdateProviderProfiles" and request.id != item.profile.id:
                raise CannotInspect("match the profile ID to the update target")
            yield from rule_endpoints(item.profile)
    elif method in PROVIDER_WRITES:
        if method in ("CreateProvider", "UpdateProvider"):
            provider = request.provider
            if method == "CreateProvider" and not provider.type:
                raise CannotInspect(PROVIDER_FIX)
            yield from provider_endpoints(
                reader, request.workspace_scope, provider.metadata.name, provider
            )
        else:
            yield from provider_endpoints(reader, request.workspace_scope, request.provider)
    else:
        raise CannotInspect("install a validator for this operation")


def inspect(method, validation, withdrawn, reader=None, policy_probe=None):
    """Return a safe reason and matched ledger ID, or two empty strings."""
    repair = ""
    try:
        if not validation.HasField("proposed_operation"):
            raise CannotInspect("supply a complete request")
        data = MessageToDict(validation.proposed_operation)
        if not data:
            raise CannotInspect("supply a complete request")
        request = ParseDict(data, REQUESTS[method]())
        if not withdrawn or method == "UndoDraftChunk":
            return "", ""

        # A malformed withdrawal cannot prove a grant safe. Removals and
        # metadata edits still work because they yield no endpoints.
        repair = next(
            (r.repair for group in withdrawn.values() for r in group if isinstance(r, InvalidRule)),
            "",
        )
        grants = operation_endpoints(method, request, Reads(reader), policy_probe)
        for endpoint, binaries in grants:
            if repair:
                raise CannotInspect(repair)
            host = checked_host(endpoint)
            for key, rules in withdrawn.items():
                if any(matches(endpoint, rule, binaries, host=host) for rule in rules):
                    return (
                        f"{method} overlaps withdrawn rule {key}. Remove the grant and retry",
                        key,
                    )
    except CannotInspect as error:
        return f"{method} cannot inspect this change. {repair or error}", ""
    except (ParseError, ValueError, TypeError, OverflowError, RecursionError):
        return f"{method} cannot parse this change. Send the v0.1.12 request fields", ""
    return "", ""
