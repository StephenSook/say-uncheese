"""Review one OpenShell draft and prove its effective policy before approval."""

import json
import re
import subprocess
from collections import Counter
from collections.abc import Callable
from copy import deepcopy
from dataclasses import KW_ONLY, dataclass, field
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import grpc
import yaml
from google.protobuf.json_format import MessageToDict

from services.broker.gateway import child_env
from services.guard.gen import datamodel_pb2 as dm
from services.guard.gen import openshell_pb2 as api
from services.guard.gen import openshell_pb2_grpc as rpc
from services.guard.gen import sandbox_pb2 as sb
from services.ledger.withdrawn_rules import concrete_binary

# advisor_proposed is set on every advisor draft; it only removes exact-host SSRF trust.
ENDPOINT_FIELDS = {"host", "port", "ports", "protocol", "enforcement", "rules", "advisor_proposed"}
PICTURE_PATH = re.compile(r"/p/[A-Za-z0-9][A-Za-z0-9_.-]{0,99}")


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate prover field")
    return fields


# The gateway bumps these each time the same denial recurs. They do not change what the
# person approves, so a repeat does not invalidate what they were shown.
REPEAT_COUNTERS = ("hit_count", "last_seen_time", "denial_summary_ids")
SHOWN_HASH_DOMAIN = b"say-uncheese/shown-draft/v2"


def _without_counters(chunk: api.PolicyChunk) -> api.PolicyChunk:
    shown = api.PolicyChunk()
    shown.CopyFrom(chunk)
    for name in REPEAT_COUNTERS:
        shown.ClearField(name)
    return shown


def shown_hash(chunk: api.PolicyChunk) -> str:
    """Digest of the whole draft as shown, unknown fields included, minus repeat counters."""
    shown = _without_counters(chunk)
    digest = sha256()
    for part in (SHOWN_HASH_DOMAIN, shown.SerializeToString(deterministic=True)):
        digest.update(len(part).to_bytes(8, "big"))
        digest.update(part)
    return digest.hexdigest()


def _has_unknown_fields(message) -> bool:
    # MessageToDict drops fields introduced after our pinned schema.
    known = deepcopy(message)
    known.DiscardUnknownFields()
    return known != message


def policy_dict(policy: sb.SandboxPolicy) -> dict:
    """Map the gateway policy to the prover's YAML field names."""
    if _has_unknown_fields(policy):
        raise ValueError("Unknown policy fields")
    data = MessageToDict(policy, preserving_proto_field_name=True)
    if data.keys() - {"version", "filesystem", "landlock", "process", "network_policies"}:
        raise ValueError("Unsupported policy type")
    if "filesystem" in data:
        data["filesystem_policy"] = data.pop("filesystem")
    for rule in data.get("network_policies", {}).values():
        for endpoint in rule.get("endpoints", []):
            if endpoint.keys() - ENDPOINT_FIELDS:
                raise ValueError("Unsupported endpoint options")
            # A provenance marker that only removes SSRF trust; not a policy YAML field.
            endpoint.pop("advisor_proposed", None)
            # The gateway stores both port fields; the prover accepts only one form.
            if "port" in endpoint and "ports" in endpoint:
                merged = sorted({endpoint.pop("port"), *endpoint.pop("ports")})
                if len(merged) == 1:
                    endpoint["port"] = merged[0]
                else:
                    endpoint["ports"] = merged
            if "enforcement" in endpoint:
                mode = endpoint["enforcement"]
                if mode not in {
                    "NETWORK_ENFORCEMENT_MODE_ENFORCE",
                    "NETWORK_ENFORCEMENT_MODE_AUDIT",
                }:
                    raise ValueError("Unknown enforcement mode")
                endpoint["enforcement"] = mode.rsplit("_", 1)[1].lower()
    return data


def _effective_ports(endpoint: sb.NetworkEndpoint) -> list[int]:
    """Every port the endpoint names, in either field (the gateway fills both).

    `port` is a proto3 scalar with no presence, so 0 means unset to the gateway as well.
    An endpoint left with no port, or with 0 in `ports`, never matches the picture port.
    """
    return sorted({*endpoint.ports, *([endpoint.port] if endpoint.port else [])})


def _normalized(rule: sb.NetworkPolicyRule) -> sb.NetworkPolicyRule:
    """Compare effective ports without changing the hashed messages."""
    copy = sb.NetworkPolicyRule()
    copy.CopyFrom(rule)
    for endpoint in copy.endpoints:
        ports = _effective_ports(endpoint)
        endpoint.ClearField("ports")
        endpoint.ports.extend(ports)
        endpoint.ClearField("port")
    return copy


@dataclass(frozen=True)
class Refused:
    field: str
    reason: str
    fix: str


@dataclass(frozen=True)
class Approved:
    policy_version: int


@dataclass(frozen=True)
class Shown:
    chunk_id: str
    review_token: str = field(repr=False)
    summary: str
    shown_sha256: str
    refusal: Refused | None
    path: str | None


REFRESH = "Refresh the draft and review it again."
GATEWAY_ERROR = Refused("gateway", "Gateway request failed.", "Check the connection and refresh.")
BAD_CANDIDATE = Refused(
    "candidate_effective_policy", "Cannot prove the reviewed rule in this policy.", REFRESH
)
BAD_PATH = Refused("path", "Wrong picture path.", "Use the exact /p/ path for this job.")
NO_PROVENANCE = Refused(
    "provenance",
    "Cannot confirm a single supervisor proposal for this draft.",
    "Request the picture again and review the new draft.",
)


@dataclass
class Approver:
    """Allow one active picture grant per helper sandbox.

    Another live picture rule exceeds the boundary, so the broker removes a grant when its job ends.
    The factory opens a fresh gateway channel for each call.
    """

    channel_factory: Callable
    _: KW_ONLY
    sandbox_workspace: str
    picture_host: str
    picture_port: int
    worker_binary: str
    prover: Path
    boundary_base: Path

    def __post_init__(self) -> None:
        # The access tool proposes the host lowercased; drafts are compared exactly.
        host = self.picture_host
        label = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
        if (
            not isinstance(host, str)
            or len(host) > 253
            or "." not in host
            or not all(label.fullmatch(part) for part in host.split("."))
            # The same exclusions as the access tool (ask_access.py), so both agree.
            or host.endswith((".local", ".internal"))
            or host == "metadata.goog"
            or re.fullmatch(r"(?:0x[0-9a-f]+|[0-9]+)(?:\.(?:0x[0-9a-f]+|[0-9]+))*", host)
        ):
            raise ValueError("picture_host must be one lowercase public DNS name")

    def _read(self, stub, sandbox):
        request = api.GetDraftPolicyRequest(
            sandbox=sandbox,
            workspace_scope=dm.WorkspaceSelector(workspace=self.sandbox_workspace),
            status_filter="pending",
        )
        return stub.GetDraftPolicy(request, timeout=10).chunks

    def _narrow(self, rule: sb.NetworkPolicyRule) -> Refused | None:
        if _has_unknown_fields(rule):
            return Refused("proposed_rule", "Unknown rule fields.", REFRESH)
        if len(rule.endpoints) != 1:
            return Refused("endpoints", "Expected one endpoint.", "Request one picture.")
        ep = rule.endpoints[0]
        if ep.host != self.picture_host or not re.fullmatch(r"[A-Za-z0-9.-]+", ep.host):
            return Refused("host", "Unexpected host.", "Use the exact picture host.")
        if _effective_ports(ep) != [self.picture_port] or not 1 <= self.picture_port <= 65535:
            return Refused("port", "Unexpected ports.", "Use only the picture port.")
        if ep.protocol != "rest":
            return Refused("protocol", "Method checks need REST.", "Use rest.")
        if ep.enforcement != sb.NETWORK_ENFORCEMENT_MODE_ENFORCE:
            return Refused("enforcement", "Traffic can pass unchecked.", "Use enforce.")
        for option, _ in ep.ListFields():
            if option.name not in ENDPOINT_FIELDS:
                return Refused(option.name, "Unexpected endpoint option.", f"Remove {option.name}.")
        if len(ep.rules) != 1:
            return Refused("rules", "Expected one allow rule.", "Request one GET path.")
        allow = ep.rules[0].allow
        if allow.method != "GET":
            return Refused("method", "Only reads are allowed.", "Request GET.")
        if not PICTURE_PATH.fullmatch(allow.path):
            return BAD_PATH
        if allow != sb.L7Allow(method="GET", path=allow.path):
            return Refused("allow", "Unexpected matchers.", "Use only method and path.")
        if (
            len(rule.binaries) != 1
            or rule.binaries[0].path != self.worker_binary
            or not concrete_binary(self.worker_binary)
        ):
            return Refused("binaries", "Wrong binary list.", "Specify only the card worker.")
        return None

    def _checked_policy(self, chunk) -> tuple[dict, dict]:
        """Build the limit independently and check the exact rule sent to the prover."""
        path = chunk.proposed_rule.endpoints[0].rules[0].allow.path
        expected = {
            "name": chunk.rule_name,
            "endpoints": [
                {
                    "host": self.picture_host,
                    "port": self.picture_port,
                    "protocol": "rest",
                    "enforcement": "enforce",
                    "rules": [{"allow": {"method": "GET", "path": path}}],
                }
            ],
            "binaries": [{"path": self.worker_binary}],
        }
        candidate = policy_dict(chunk.candidate_effective_policy)
        rule = deepcopy(candidate.get("network_policies", {}).get(chunk.rule_name, {}))
        for endpoint in rule.get("endpoints", []):
            if "port" not in endpoint and endpoint.get("ports") == [self.picture_port]:
                endpoint["port"] = endpoint.pop("ports")[0]
        if rule != expected:
            raise ValueError("Converted rule differs from the picture grant")
        return candidate, expected

    def _show(self, chunk, *, duplicate=False, logs=None) -> Shown:
        rule = chunk.proposed_rule
        refusal = self._narrow(rule)
        summary = "Cannot grant this rule"
        path = None
        if not refusal:
            ep = rule.endpoints[0]
            path = ep.rules[0].allow.path
            summary = f"GET https://{ep.host}:{self.picture_port}{path} for the card worker"
            candidate = chunk.candidate_effective_policy.network_policies.get(chunk.rule_name)
            if not chunk.id or duplicate:
                refusal = Refused("chunk_id", "Expected one pending draft.", REFRESH)
            elif not chunk.review_token.strip():
                refusal = Refused("review_token", "Missing review token.", REFRESH)
            elif chunk.application_error:
                refusal = Refused("application_error", "Gateway cannot apply this rule.", REFRESH)
            elif not chunk.HasField("created_time"):
                refusal = NO_PROVENANCE
            elif (
                not chunk.rule_name
                or candidate is None
                or _normalized(candidate) != _normalized(rule)
            ):
                refusal = BAD_CANDIDATE
            else:
                try:
                    self._checked_policy(chunk)
                except ValueError:
                    refusal = BAD_CANDIDATE
        if not refusal and _has_unknown_fields(chunk):
            refusal = Refused("chunk", "Unknown draft fields.", REFRESH)
        if not refusal and logs is not None:
            refusal = self._provenance(logs, chunk)
        return Shown(chunk.id, chunk.review_token, summary, shown_hash(chunk), refusal, path)

    def pending(self, sandbox: str) -> list[Shown] | Refused:
        try:
            with self.channel_factory() as channel:
                stub = rpc.OpenShellStub(channel)
                chunks = self._read(stub, sandbox)
                counts = Counter(c.id for c in chunks)
                pending = [c for c in chunks if c.status == "pending"]
                oldest = min(
                    (c.created_time for c in pending if c.HasField("created_time")),
                    key=lambda t: (t.seconds, t.nanos),
                    default=None,
                )
                logs = self._logs(stub, sandbox, oldest) if oldest is not None else []
                return [self._show(c, duplicate=counts[c.id] > 1, logs=logs) for c in pending]
        except (grpc.RpcError, OSError, ValueError):
            return GATEWAY_ERROR

    def _logs(self, stub, sandbox, since):
        request = api.GetSandboxLogsRequest(
            sandbox=sandbox,
            workspace_scope=dm.WorkspaceSelector(workspace=self.sandbox_workspace),
            lines=2000,
            sources=["sandbox"],
            since_time=since,
        )
        request.since_time.seconds -= 10
        return stub.GetSandboxLogs(request, timeout=10).logs

    def _provenance(self, logs, chunk) -> Refused | None:
        mentions = [line for line in logs if line.source == "sandbox" and chunk.id in line.message]
        if len(mentions) != 1 or mentions[0].target != "ocsf":
            return NO_PROVENANCE
        chunk_id = re.escape(chunk.id)
        pattern = (
            rf"CONFIG:PROPOSED \[INFO\] agent_authored proposal chunk:{chunk_id} "
            rf"on (\S+):([0-9]+) \[(\S+) (\S+)\] by (\S+) \[chunk_id:{chunk_id}\]"
        )
        match = re.fullmatch(pattern, mentions[0].message)
        rule = chunk.proposed_rule
        ep = rule.endpoints[0]
        allow = ep.rules[0].allow
        port = ep.port or ep.ports[0]
        expected = (ep.host, str(port), allow.method, allow.path, rule.binaries[0].path)
        return None if match and match.groups() == expected else NO_PROVENANCE

    def _prove(self, chunk) -> Refused | None:
        try:
            candidate, expected = self._checked_policy(chunk)
        except ValueError:
            return BAD_CANDIDATE
        try:
            boundary = yaml.safe_load(self.boundary_base.read_text(encoding="utf-8"))
            if not isinstance(boundary, dict) or not boundary.get("version"):
                raise ValueError
            rules = boundary.setdefault("network_policies", {})
            if not isinstance(rules, dict) or chunk.rule_name in rules:
                raise ValueError
            rules[chunk.rule_name] = expected
        except (OSError, ValueError, yaml.YAMLError):
            return Refused("boundary_base", "Invalid boundary.", "Supply a base without this rule.")

        try:
            with TemporaryDirectory() as directory:
                policy = Path(directory) / "candidate.yaml"
                limit = Path(directory) / "boundary.yaml"
                policy.write_text(yaml.safe_dump(candidate), encoding="utf-8")
                limit.write_text(yaml.safe_dump(boundary), encoding="utf-8")
                result = subprocess.run(
                    [self.prover, "check", policy, "--boundary", limit, "-o", "json"],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    timeout=30,
                    env=child_env(),
                )
        except (OSError, subprocess.TimeoutExpired, yaml.YAMLError):
            return Refused("prover", "Check could not run.", "Check the prover and its files.")
        try:
            proof = json.loads(result.stdout, object_pairs_hook=_unique_fields)
        except (ValueError, RecursionError):
            proof = None
        # A conflicting text result can veto the JSON. Text alone cannot grant access.
        lines = [
            line for line in result.stderr.splitlines() if line.lstrip().startswith(b"result:")
        ]
        if (
            result.returncode
            or (lines and lines != [b"result: within_boundary"])
            or not isinstance(proof, dict)
            or proof.get("check") != "boundary"
            or proof.get("result") != "within_boundary"
            or type(proof.get("exit_code")) is not int
            or proof["exit_code"] != 0
        ):
            return Refused(
                "prover", "Policy did not pass.", "Check the candidate against the boundary."
            )
        return None

    def _find_pending(self, stub, sandbox, chunk_id) -> api.PolicyChunk | None:
        matches = [c for c in self._read(stub, sandbox) if c.id == chunk_id]
        if len(matches) != 1 or matches[0].status != "pending":
            return None
        return matches[0]

    def approve(
        self, sandbox: str, chunk_id: str, shown_sha256: str, picture_path: str, **extra
    ) -> Approved | Refused:
        if extra:
            name = next(iter(extra))
            return Refused(name, "Unexpected approval field.", f"Remove {name}.")
        if not isinstance(picture_path, str) or not PICTURE_PATH.fullmatch(picture_path):
            return BAD_PATH
        try:
            with self.channel_factory() as channel:
                stub = rpc.OpenShellStub(channel)
                chunk = self._find_pending(stub, sandbox, chunk_id)
                if chunk is None:
                    return Refused("chunk_id", "Expected one pending draft.", REFRESH)
                shown = self._show(chunk)
                if shown.shown_sha256 != shown_sha256:
                    return Refused("shown_sha256", "The draft changed.", REFRESH)
                if shown.refusal:
                    return shown.refusal
                if picture_path != shown.path:
                    return BAD_PATH
                logs = self._logs(stub, sandbox, chunk.created_time)
                refusal = self._provenance(logs, chunk) or self._prove(chunk)
                if refusal:
                    return refusal
                request = api.ApproveDraftChunkRequest(
                    sandbox=sandbox,
                    workspace_scope=dm.WorkspaceSelector(workspace=self.sandbox_workspace),
                    chunk_id=shown.chunk_id,
                    review_token=shown.review_token,
                    request_id=str(uuid4()),
                )
                latest = self._find_pending(stub, sandbox, chunk_id)
                if latest is None:
                    return Refused("chunk_id", "Expected one pending draft.", REFRESH)
                if shown_hash(latest) != shown_sha256 or _without_counters(
                    latest
                ) != _without_counters(chunk):
                    return Refused("shown_sha256", "The draft changed.", REFRESH)
                response = stub.ApproveDraftChunk(request, timeout=10)
                return Approved(response.policy_version)
        except grpc.RpcError as error:
            if getattr(error, "code", lambda: None)() == grpc.StatusCode.FAILED_PRECONDITION:
                return Refused("review_token", "The live policy changed.", REFRESH)
            return GATEWAY_ERROR
        except (OSError, ValueError):
            return GATEWAY_ERROR
