"""Verify the guard contract without starting a server."""

import tomllib
from pathlib import Path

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
