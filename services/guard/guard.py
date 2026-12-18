"""OpenShell withdrawal guard for local gateway writes."""

import argparse
import json
import os
import re
import secrets
import sqlite3
import stat
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import grpc

from . import ledger_adapter as ledger
from . import matching
from .gen import gateway_interceptor_pb2 as pb
from .gen import gateway_interceptor_pb2_grpc as rpc
from .gen import openshell_pb2_grpc as gateway_rpc

NAME = "withdrawal-guard"
DEFAULT_LISTEN = "unix:///run/say-uncheese/guard.sock"
CAPABILITY = "openshell.gateway-interceptor.contract"


def service_for(method):
    return "openshell.v1.SandboxUpdates" if method == "UpdateSandbox" else "openshell.v1.OpenShell"


def binding_id(method):
    return f"validate-{method}"


KNOWN_BINDINGS = frozenset(binding_id(method) for method in matching.REQUESTS)


class Guard(rpc.GatewayInterceptorServicer):
    def __init__(self, state, reader=None, policy_probe=None):
        self.state = state
        self.reader = reader
        self.policy_probe = policy_probe

    def Describe(self, request, context):
        peer = request.gateway
        if (
            peer.protocol_version.major != 1
            or CAPABILITY not in peer.supported_capabilities
            or not set(peer.required_capabilities).issubset({CAPABILITY})
        ):
            context.abort(grpc.StatusCode.FAILED_PRECONDITION, "incompatible gateway protocol")
        manifest = pb.InterceptorManifest(
            name=NAME, failure_policy="fail_closed", provider_profiles=False
        )
        meta = manifest.extension
        meta.protocol_version.major = 1
        meta.protocol_version.minor = 0
        meta.implementation_name = NAME
        meta.implementation_version = "0.3.0"
        meta.supported_capabilities.append(CAPABILITY)
        meta.required_capabilities.append(CAPABILITY)
        for method in matching.REQUESTS:
            manifest.bindings.add(
                id=binding_id(method),
                selector=pb.InterceptorSelector(rpc=f"{service_for(method)}/{method}"),
                phases=[pb.GATEWAY_INTERCEPTOR_PHASE_VALIDATE],
                failure_policy="fail_closed",
            )
        return manifest

    def SnapshotProviderProfiles(self, request, context):
        context.abort(grpc.StatusCode.UNIMPLEMENTED, "provider profiles disabled")

    def Evaluate(self, request, context):
        phase = request.WhichOneof("phase")
        method = request.method
        if (
            request.service != service_for(method)
            or method not in matching.REQUESTS
            or not (phase == "validate" or (phase == "post_commit" and method == "UpdateConfig"))
        ):
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "unsupported evaluation")

        try:
            # The gateway logs its request_id beside our annotations, so this id joins
            # the gateway's line to our decisions.jsonl row.
            decision_id = secrets.token_hex(16)
            reason, key = "", ""
            decision = "observe"
            if phase == "validate":
                with ledger.locked(self.state) as snapshot:
                    rules = snapshot.rules
                # Gateway reads must never block owner changes or other reads.
                reason, key = matching.inspect(
                    method, request.validate, rules, self.reader, self.policy_probe
                )
            with ledger.locked(self.state) as current:
                if phase == "validate":
                    if current != snapshot:
                        reason, key = f"{method} withdrawal history changed. Refresh and retry", ""
                    decision = "deny" if reason else "allow"
                record = {
                    "time": datetime.now(UTC).isoformat(),
                    "decision_id": decision_id,
                    # Log only ids from our own manifest, never other request text.
                    "binding_id": (
                        request.binding_id if request.binding_id in KNOWN_BINDINGS else None
                    ),
                    "method": method,
                    "phase": phase,
                    "decision": decision,
                    "matched_rule_id": key or None,
                    "ledger_revision": current.revision,
                }
                with (self.state.parent / "decisions.jsonl").open("a") as log:
                    log.write(json.dumps(record) + "\n")
                    log.flush()
                    os.fsync(log.fileno())
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
            context.abort(grpc.StatusCode.INTERNAL, "withdrawal state or decision log unavailable")

        annotations = {"decision": decision, "decision_id": decision_id}
        if key:
            annotations["withdrawn_rule_id"] = key
        return pb.InterceptorResult(
            allowed=not reason,
            reason=reason,
            status_code="PERMISSION_DENIED" if reason else "",
            log_annotations=annotations,
        )


def make_server(state=ledger.DEFAULT_LEDGER, reader=None, policy_probe=None):
    server = grpc.server(ThreadPoolExecutor(max_workers=20))
    rpc.add_GatewayInterceptorServicer_to_server(Guard(state, reader, policy_probe), server)
    return server


def listen_address(value):
    if re.fullmatch(r"unix:///(?:[^/%?#\0]+/)*[^/%?#\0]+", value) and ".." not in value.split("/"):
        return value
    tcp = re.fullmatch(r"127\.0\.0\.1:([0-9]{1,5})", value)
    if tcp and 1 <= int(tcp[1]) <= 65535:
        return value
    raise argparse.ArgumentTypeError("expected unix:///absolute/path.sock or 127.0.0.1:PORT")


def bind_listener(server, address):
    sock = None
    if address.startswith("unix://"):
        sock = Path(address.removeprefix("unix://"))
        sock.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        directory = sock.parent.lstat()
        if (
            not stat.S_ISDIR(directory.st_mode)
            or directory.st_uid != os.geteuid()
            or stat.S_IMODE(directory.st_mode) != 0o700
        ):
            raise ValueError("use a private socket directory owned by the guard with mode 0700")
    if not server.add_insecure_port(address):
        raise ValueError("cannot bind listener")
    if sock is not None:
        if not stat.S_ISSOCK(sock.lstat().st_mode):
            raise ValueError("expected a Unix socket")
        sock.chmod(0o600)


def reader_channel(target, ca, client_cert=None, client_key=None):
    """Only the operator selects the gateway. Never forward caller credentials.

    The guard authenticates its own reads with either a bearer token from
    WITHDRAWAL_GUARD_TOKEN or the operator's mTLS client certificate (the same
    identity the local CLI uses). With neither, it refuses to start.
    """
    if ca is None:
        raise ValueError("--gateway requires --gateway-ca")
    token = os.environ.get("WITHDRAWAL_GUARD_TOKEN", "").strip()
    if token and (not token.isascii() or any(not 33 <= ord(c) <= 126 for c in token)):
        raise ValueError("WITHDRAWAL_GUARD_TOKEN has invalid characters")
    if bool(client_cert) != bool(client_key):
        raise ValueError("--gateway-client-cert and --gateway-client-key go together")
    if not token and not client_cert:
        raise ValueError(
            "set WITHDRAWAL_GUARD_TOKEN or pass --gateway-client-cert and --gateway-client-key"
        )
    if (
        not re.fullmatch(r"[A-Za-z0-9.-]+:[0-9]{1,5}", target)
        or not 1 <= int(target.split(":")[1]) <= 65535
    ):
        raise ValueError("expected a TLS gateway host:port")
    private_key = None
    if client_key:
        with client_key.open("rb") as stream:
            if os.fstat(stream.fileno()).st_mode & 0o044:
                raise ValueError("set --gateway-client-key permissions to 0600")
            private_key = stream.read()
    tls = grpc.ssl_channel_credentials(
        root_certificates=ca.read_bytes(),
        private_key=private_key,
        certificate_chain=client_cert.read_bytes() if client_cert else None,
    )
    if not token:
        return grpc.secure_channel(target, tls)
    auth = grpc.access_token_call_credentials(token)
    return grpc.secure_channel(target, grpc.composite_channel_credentials(tls, auth))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ledger", type=Path, default=ledger.DEFAULT_LEDGER)
    parser.add_argument(
        "--listen",
        default=DEFAULT_LISTEN,
        type=listen_address,
        help="private Unix socket (default %(default)s)",
    )
    parser.add_argument(
        "--allow-loopback-tcp", action="store_true", help="permit --listen 127.0.0.1:PORT"
    )
    parser.add_argument("--gateway", help="TLS gateway host:port for scoped reads")
    parser.add_argument("--gateway-ca", type=Path, help="PEM trust root for the gateway")
    parser.add_argument("--policy-probe", help="existing sandbox name for checking global policy")
    parser.add_argument(
        "--gateway-client-cert", type=Path, help="PEM client certificate for mTLS reads"
    )
    parser.add_argument("--gateway-client-key", type=Path, help="PEM client key for mTLS reads")
    args = parser.parse_args()
    if not args.listen.startswith("unix://") and not args.allow_loopback_tcp:
        parser.error("TCP requires --allow-loopback-tcp")
    if args.gateway and not args.gateway_ca:
        parser.error("--gateway requires --gateway-ca")
    if args.policy_probe and not args.gateway:
        parser.error("--policy-probe requires --gateway")
    if args.gateway_ca and not args.gateway:
        parser.error("--gateway-ca requires --gateway")
    if (args.gateway_client_cert or args.gateway_client_key) and not args.gateway:
        parser.error("--gateway-client-cert and --gateway-client-key require --gateway")
    os.umask(0o077)
    channel = None
    try:
        channel = (
            reader_channel(
                args.gateway, args.gateway_ca, args.gateway_client_cert, args.gateway_client_key
            )
            if args.gateway
            else None
        )
        server = make_server(
            args.ledger,
            reader=gateway_rpc.OpenShellStub(channel) if channel else None,
            policy_probe=args.policy_probe,
        )
        bind_listener(server, args.listen)
        server.start()
        try:
            server.wait_for_termination()
        except KeyboardInterrupt:
            server.stop(2).wait()
    except (ValueError, OSError, RuntimeError) as error:
        parser.error(str(error))
    finally:
        if channel:
            channel.close()


if __name__ == "__main__":
    main()
