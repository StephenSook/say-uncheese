"""Verify the guard contract without starting a server."""

import tomllib
from pathlib import Path

import grpc
import pytest

from services.broker.gateway import GUARD_BINDINGS
from services.guard import guard
from services.guard.gen import gateway_interceptor_pb2 as pb


def test_guard_describes_exactly_the_manifest_rpcs():
    path = Path(guard.__file__).with_name("manifest.toml")
    (config,) = tomllib.loads(path.read_text())["openshell"]["gateway"]["interceptors"]
    request = pb.DescribeRequest()
    request.gateway.protocol_version.major = 1
    request.gateway.supported_capabilities.append(guard.CAPABILITY)
    manifest = guard.Guard(None).Describe(request, None)
    configured = [row["rpc"] for row in config["bindings"]]
    described = [binding.selector.rpc for binding in manifest.bindings]
    assert len(configured) == len(described) == GUARD_BINDINGS == 18
    assert len(set(described)) == 18
    assert set(described) == set(configured)


def test_guard_down_requires_fail_closed_warning_for_denied_request(tmp_path):
    from tests.live.test_guarded_gateway import assert_refusal

    log = tmp_path / "gateway.log"
    request = 'request{method=POST path="/openshell.v1.OpenShell/UpdateConfig" request_id="call"'
    warning = (
        request + "}: openshell_gateway_interceptors::runtime: gateway interceptor failed closed "
        "interceptor=withdrawal-guard binding_id=validate-UpdateConfig\n"
    )

    def response(status):
        return (
            request + f' rpc.grpc.status_code={status.value[0]} otel.status_code="ERROR"'
            "}: openshell_server::multiplex: response status=200\n"
        )

    denied = grpc.StatusCode.PERMISSION_DENIED
    refusal = response(denied)
    log.write_text(warning + refusal)
    assert_refusal(tmp_path, 0, denied, None)

    for prefix in ("", warning.replace("call", "earlier")):
        log.write_text(prefix + refusal)
        with pytest.raises(AssertionError):
            assert_refusal(tmp_path, 0, denied, None)
    log.write_text(warning + refusal)
    with pytest.raises(AssertionError):
        assert_refusal(tmp_path, len(warning.encode()), denied, None)
    unavailable = grpc.StatusCode.UNAVAILABLE
    log.write_text(warning + response(unavailable))
    with pytest.raises(AssertionError):
        assert_refusal(tmp_path, 0, unavailable, None)
