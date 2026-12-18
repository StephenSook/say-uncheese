"""The installed bindings must resolve their sibling modules inside the package."""

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_protocol_bindings():
    from services.guard.gen import gateway_interceptor_pb2_grpc as interceptor
    from services.guard.gen import openshell_pb2 as api
    from services.guard.gen import openshell_pb2_grpc as gateway

    assert interceptor.GatewayInterceptorStub
    assert gateway.OpenShellStub
    assert api.CreateSandboxRequest(workload_template="named").workload_template == "named"


def test_exact_gateway_bindings():
    path = ROOT / "services/guard/manifest.toml"
    (config,) = tomllib.loads(path.read_text())["openshell"]["gateway"]["interceptors"]
    assert config["failure_policy"] == "fail_closed"
    assert config["binding_policy"] == "exact"
    bindings = config["bindings"]
    assert len(bindings) == len({b["rpc"] for b in bindings}) == 18
    assert all(b["phases"] == ["validate"] for b in bindings)
    methods = """
        UpdateConfig CreateSandbox StartSandbox ResumeSandbox SubmitPolicyAnalysis
        ApproveDraftChunk ApproveAllDraftChunks EditDraftChunk UndoDraftChunk
        UpdateProviderProfiles ImportProviderProfiles AttachSandboxProvider CreateProvider
        UpdateProvider ConfigureProviderRefresh RotateProviderCredential DeleteProviderRefresh
    """
    assert {b["rpc"] for b in bindings} == {
        *(f"openshell.v1.OpenShell/{method}" for method in methods.split()),
        "openshell.v1.SandboxUpdates/UpdateSandbox",
    }
