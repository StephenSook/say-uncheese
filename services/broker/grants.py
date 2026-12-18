"""Review one OpenShell draft and prove its effective policy before approval."""

import re
import subprocess
from collections.abc import Callable
from dataclasses import KW_ONLY, dataclass, field
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import grpc
import yaml
from google.protobuf.json_format import MessageToDict

from services.guard.gen import datamodel_pb2 as dm
from services.guard.gen import openshell_pb2 as api
from services.guard.gen import openshell_pb2_grpc as rpc
from services.guard.gen import sandbox_pb2 as sb
from services.ledger.withdrawn_rules import concrete_binary

ENDPOINT_FIELDS = {"host", "port", "ports", "protocol", "enforcement", "rules"}


def shown_hash(chunk: api.PolicyChunk) -> str:
    digest = sha256()
    for part in (
        chunk.id.encode(),
        chunk.review_token.encode(),
        chunk.proposed_rule.SerializeToString(deterministic=True),
        chunk.candidate_effective_policy.SerializeToString(deterministic=True),
    ):
        digest.update(len(part).to_bytes(8, "big"))
        digest.update(part)
    return digest.hexdigest()


def policy_dict(policy: sb.SandboxPolicy) -> dict:
    """Map the gateway policy to the prover's YAML field names."""
    # MessageToDict drops fields introduced after our pinned schema.
    known = sb.SandboxPolicy()
    known.CopyFrom(policy)
    known.DiscardUnknownFields()
    if known != policy:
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
            if "enforcement" in endpoint:
                mode = endpoint["enforcement"]
                if mode not in {
                    "NETWORK_ENFORCEMENT_MODE_ENFORCE",
                    "NETWORK_ENFORCEMENT_MODE_AUDIT",
                }:
                    raise ValueError("Unknown enforcement mode")
                endpoint["enforcement"] = mode.rsplit("_", 1)[1].lower()
    return data


def _normalized(rule: sb.NetworkPolicyRule) -> sb.NetworkPolicyRule:
    """Compare port and single-item ports without changing the hashed messages."""
    copy = sb.NetworkPolicyRule()
    copy.CopyFrom(rule)
    for endpoint in copy.endpoints:
        if endpoint.port and not endpoint.ports:
            endpoint.ports.append(endpoint.port)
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


REFRESH = "Refresh the draft and review it again."
GATEWAY_ERROR = Refused("gateway", "Gateway request failed.", "Check the connection and refresh.")
BAD_CANDIDATE = Refused(
    "candidate_effective_policy", "Cannot prove the reviewed rule in this policy.", REFRESH
)


@dataclass
class Approver:
    """The factory opens a fresh gateway channel, for example with reader_channel."""

    channel_factory: Callable
    _: KW_ONLY
    sandbox_workspace: str
    picture_host: str
    picture_port: int
    worker_binary: str
    prover: Path
    boundary_base: Path

    def _read(self, stub, sandbox):
        request = api.GetDraftPolicyRequest(
            sandbox=sandbox,
            workspace_scope=dm.WorkspaceSelector(workspace=self.sandbox_workspace),
            status_filter="pending",
        )
        return stub.GetDraftPolicy(request, timeout=10).chunks

    def _narrow(self, rule: sb.NetworkPolicyRule) -> Refused | None:
        if len(rule.endpoints) != 1:
            return Refused("endpoints", "Expected one endpoint.", "Request one picture.")
        ep = rule.endpoints[0]
        if ep.host != self.picture_host or not re.fullmatch(r"[A-Za-z0-9.-]+", ep.host):
            return Refused("host", "Unexpected host.", "Use the exact picture host.")
        ports = list(ep.ports) or [ep.port]
        if (ep.port and ep.ports) or ports != [self.picture_port] or not 1 <= ports[0] <= 65535:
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
        if not re.fullmatch(r"/[A-Za-z0-9_~+/-]*", allow.path) or "//" in allow.path:
            return Refused(
                "path", "Path is not literal.", "Use one absolute path without dots or globs."
            )
        if allow != sb.L7Allow(method="GET", path=allow.path):
            return Refused("allow", "Unexpected matchers.", "Use only method and path.")
        if (
            len(rule.binaries) != 1
            or rule.binaries[0].path != self.worker_binary
            or not concrete_binary(self.worker_binary)
        ):
            return Refused("binaries", "Wrong binary list.", "Specify only the card worker.")
        return None

    def _show(self, chunk) -> Shown:
        rule = chunk.proposed_rule
        refusal = self._narrow(rule)
        summary = "Cannot grant this rule"
        if not refusal:
            ep = rule.endpoints[0]
            path = ep.rules[0].allow.path
            summary = f"GET https://{ep.host}:{self.picture_port}{path} for the card worker"
            candidate = chunk.candidate_effective_policy.network_policies.get(chunk.rule_name)
            if not chunk.id:
                refusal = Refused("chunk_id", "Missing draft ID.", REFRESH)
            elif not chunk.review_token.strip():
                refusal = Refused("review_token", "Missing review token.", REFRESH)
            elif chunk.application_error:
                refusal = Refused("application_error", "Gateway cannot apply this rule.", REFRESH)
            # SubmitPolicyAnalysisRequest has this mode. The pinned PolicyChunk
            # lacks it. Neither a rule name nor a rationale proves the origin.
            elif getattr(chunk, "analysis_mode", None) != "agent_authored":
                refusal = Refused(
                    "analysis_mode",
                    "Unverified agent proposal.",
                    "Use a gateway that reports agent_authored on the reviewed chunk.",
                )
            elif (
                not chunk.rule_name
                or candidate is None
                or _normalized(candidate) != _normalized(rule)
            ):
                refusal = BAD_CANDIDATE
        return Shown(chunk.id, chunk.review_token, summary, shown_hash(chunk), refusal)

    def pending(self, sandbox: str) -> list[Shown] | Refused:
        try:
            with self.channel_factory() as channel:
                chunks = self._read(rpc.OpenShellStub(channel), sandbox)
                return [self._show(c) for c in chunks if c.status == "pending"]
        except (grpc.RpcError, OSError, ValueError):
            return GATEWAY_ERROR

    def _prove(self, chunk) -> Refused | None:
        try:
            candidate = policy_dict(chunk.candidate_effective_policy)
        except ValueError:
            return BAD_CANDIDATE
        try:
            boundary = yaml.safe_load(self.boundary_base.read_text(encoding="utf-8"))
            if not isinstance(boundary, dict) or not boundary.get("version"):
                raise ValueError
            rules = boundary.setdefault("network_policies", {})
            if not isinstance(rules, dict) or chunk.rule_name in rules:
                raise ValueError
            rules[chunk.rule_name] = candidate["network_policies"][chunk.rule_name]
        except (OSError, ValueError, yaml.YAMLError):
            return Refused("boundary_base", "Invalid boundary.", "Supply a base without this rule.")

        try:
            with TemporaryDirectory() as directory:
                policy = Path(directory) / "candidate.yaml"
                limit = Path(directory) / "boundary.yaml"
                policy.write_text(yaml.safe_dump(candidate), encoding="utf-8")
                limit.write_text(yaml.safe_dump(boundary), encoding="utf-8")
                result = subprocess.run(
                    [self.prover, "check", policy, "--boundary", limit],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    timeout=30,
                )
        except (OSError, subprocess.TimeoutExpired, yaml.YAMLError):
            return Refused("prover", "Check could not run.", "Check the prover and its files.")
        lines = [
            line for line in result.stdout.split(b"\n") if line.lstrip().startswith(b"result:")
        ]
        if result.returncode or lines != [b"result: within_boundary"]:
            return Refused(
                "prover", "Policy did not pass.", "Check the candidate against the boundary."
            )
        return None

    def approve(
        self, sandbox: str, chunk_id: str, shown_sha256: str, **extra
    ) -> Approved | Refused:
        if extra:
            name = next(iter(extra))
            return Refused(name, "Unexpected approval field.", f"Remove {name}.")
        try:
            with self.channel_factory() as channel:
                stub = rpc.OpenShellStub(channel)
                matches = [c for c in self._read(stub, sandbox) if c.id == chunk_id]
                if len(matches) != 1 or matches[0].status != "pending":
                    return Refused("chunk_id", "Expected one pending draft.", REFRESH)
                chunk = matches[0]
                shown = self._show(chunk)
                if shown.shown_sha256 != shown_sha256:
                    return Refused("shown_sha256", "The draft changed.", REFRESH)
                refusal = shown.refusal or self._prove(chunk)
                if refusal:
                    return refusal
                request = api.ApproveDraftChunkRequest(
                    sandbox=sandbox,
                    workspace_scope=dm.WorkspaceSelector(workspace=self.sandbox_workspace),
                    chunk_id=shown.chunk_id,
                    review_token=shown.review_token,
                    request_id=str(uuid4()),
                )
                response = stub.ApproveDraftChunk(request, timeout=10)
                return Approved(response.policy_version)
        except grpc.RpcError as error:
            if getattr(error, "code", lambda: None)() == grpc.StatusCode.FAILED_PRECONDITION:
                return Refused("review_token", "The live policy changed.", REFRESH)
            return GATEWAY_ERROR
        except (OSError, ValueError):
            return GATEWAY_ERROR
