"""Exercise the registered protobuf codecs in memory and over loopback TLS."""

import subprocess
from concurrent.futures import ThreadPoolExecutor

import grpc
import pytest

from services.guard.gen import openshell_pb2 as api
from services.guard.gen import openshell_pb2_grpc as gateway_rpc
from services.guard.gen import sandbox_pb2 as sb
from services.ledger import Ledger


@pytest.fixture(params=["memory", pytest.param("tls", marks=pytest.mark.live)])
def transport(request):
    return request.param


class Aborted(grpc.RpcError):
    def __init__(self, status, details):
        super().__init__(details)
        self.status = status

    def code(self):
        return self.status


class Context:
    def abort(self, status, details):
        raise Aborted(status, details)


class MemoryChannel:
    def __init__(self):
        self.handlers = {}

    def add_generic_rpc_handlers(self, handlers):
        pass

    def add_registered_method_handlers(self, service, handlers):
        for method, handler in handlers.items():
            self.handlers[f"/{service}/{method}"] = handler

    def unary_unary(self, method, request_serializer, response_deserializer, **kwargs):
        handler = self.handlers[method]

        def call(request, **options):
            decoded = handler.request_deserializer(request_serializer(request))
            response = handler.unary_unary(decoded, Context())
            return response_deserializer(handler.response_serializer(response))

        return call


@pytest.fixture
def state(tmp_path):
    path = tmp_path / "ledger.db"
    Ledger(path).close()
    return path


@pytest.fixture
def client(state, transport, gateway):
    from services.guard import guard

    if transport == "memory":
        channel = MemoryChannel()
        guard.rpc.add_GatewayInterceptorServicer_to_server(
            guard.Guard(state, gateway.reader, "reference"), channel
        )
        yield guard.rpc.GatewayInterceptorStub(channel)
        return

    server = guard.make_server(state, reader=gateway.reader, policy_probe="reference")
    port = server.add_insecure_port("127.0.0.1:0")
    assert port > 0
    server.start()
    try:
        with grpc.insecure_channel(f"127.0.0.1:{port}") as channel:
            yield guard.rpc.GatewayInterceptorStub(channel)
    finally:
        assert server.stop(0).wait(5)


class Gateway(gateway_rpc.OpenShellServicer):
    """Synthetic reads. Unknown provider names and scopes never fall back."""

    def __init__(self):
        self.draft = api.GetDraftPolicyResponse()
        self.config = sb.GetSandboxConfigResponse(
            policy_source=sb.POLICY_SOURCE_SANDBOX,
            configuration_admitted=True,
            policy=sb.SandboxPolicy(version=1),
        )
        self.calls = []
        self.providers = {}
        self.profiles = {}
        self.on_draft = None
        self.failure = None
        self.reader = self

    def check(self, query, context):
        if (
            context is not None
            and dict(context.invocation_metadata()).get("authorization") != "Bearer fixture-only"
        ):
            context.abort(grpc.StatusCode.UNAUTHENTICATED, "wrong bearer")
        self.calls.append(query)
        if self.failure:
            (context or Context()).abort(self.failure, "private upstream error")

    def GetDraftPolicy(self, request, context=None, *, timeout=None):
        self.check(request, context)
        if self.on_draft:
            self.on_draft()
        return self.draft

    def GetSandboxConfig(self, request, context=None, *, timeout=None):
        self.check(request, context)
        return self.config

    def GetProvider(self, request, context=None, *, timeout=None):
        self.check(request, context)
        provider = self.providers.get((request.workspace_scope.workspace, request.name))
        if provider is None:
            (context or Context()).abort(grpc.StatusCode.NOT_FOUND, "missing provider")
        return api.ProviderResponse(provider=provider)

    def GetProviderProfile(self, request, context=None, *, timeout=None):
        self.check(request, context)
        scope = request.workspace_scope.workspace if request.HasField("workspace_scope") else None
        profile = self.profiles.get((scope, request.id))
        if profile is None:
            (context or Context()).abort(grpc.StatusCode.NOT_FOUND, "missing profile")
        return api.ProviderProfileResponse(profile=profile)


@pytest.fixture(scope="session")
def tls_pair():
    # A disposable key stays in memory. Only the public certificate goes to disk.
    key = subprocess.check_output(["openssl", "genrsa", "2048"])
    cert = subprocess.check_output(
        [
            "openssl",
            "req",
            "-x509",
            "-new",
            "-key",
            "/dev/stdin",
            "-days",
            "1",
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
        ],
        input=key,
    )
    return key, cert


@pytest.fixture
def gateway(transport, request, tmp_path, monkeypatch):
    service = Gateway()
    if transport == "memory":
        yield service
        return
    from services.guard import guard

    key, cert = request.getfixturevalue("tls_pair")
    ca = tmp_path / "fixture-ca.pem"
    ca.write_bytes(cert)
    monkeypatch.setenv("WITHDRAWAL_GUARD_TOKEN", "fixture-only")
    server = grpc.server(ThreadPoolExecutor(max_workers=20))
    gateway_rpc.add_OpenShellServicer_to_server(service, server)
    port = server.add_secure_port("127.0.0.1:0", grpc.ssl_server_credentials([(key, cert)]))
    assert port > 0
    server.start()
    try:
        with guard.reader_channel(f"127.0.0.1:{port}", ca) as channel:
            service.reader = gateway_rpc.OpenShellStub(channel)
            yield service
    finally:
        assert server.stop(0).wait(5)
