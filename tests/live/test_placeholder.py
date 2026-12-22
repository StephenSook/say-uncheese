"""OS02. Use one static credential at two policy-allowed HTTP origins."""

import hashlib
import secrets
import socket
import subprocess
from pathlib import Path

import grpc
import pytest

from services.guard.gen import openshell_pb2 as api
from tests.egress import check, harness, placeholder
from tests.egress.test_egress import origin
from tests.live.gateway_fixture import ASSET, PICTURE, SCOPE, call, evidence, gateway

pytestmark = pytest.mark.live
PROFILE = harness.ROOT / "providers/picture.yaml"
NAME = "su-placeholder"
OTHER = "other.test"


def create_provider(gw):
    # The CLI reads the bare key name from its own environment. Never give the
    # value to pytest, the gateway's child environment, argv or a log file.
    key = secrets.token_hex(16)
    result = subprocess.run(
        [
            str(gw.cli),
            "-g",
            gw.name,
            "provider",
            "create",
            "--name",
            "reader",
            "--type",
            "picture",
            "--credential",
            "PICTURE_READ_KEY",
        ],
        env=dict(gw.env(), PICTURE_READ_KEY=key),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=60,
    )
    if result.returncode:
        raise RuntimeError(f"provider create exited with status {result.returncode}")
    digest = hashlib.sha256(key.encode()).hexdigest()
    return digest, hashlib.sha256(f"Bearer {key}".encode()).hexdigest()


def check_import(client, profile, host, *, denied):
    # Use fresh IDs so a collision with the original cannot explain a refusal.
    request = api.ImportProviderProfilesRequest(workspace_scope=SCOPE)
    candidate = request.profiles.add(profile=profile).profile
    candidate.id = "picture-overlap" if denied else "picture-other"
    for field in ("resource_version", "scope", "source"):
        candidate.ClearField(field)
    (endpoint,) = candidate.endpoints
    endpoint.host = host
    path, _ = client.gw.decisions_since
    offset = path.stat().st_size
    status, reply = call(client.stub.ImportProviderProfiles, request)
    client.record("ImportProviderProfiles", host=host, status=status.name)
    (row,) = client.decisions(offset)
    assert row["binding_id"] == "validate-ImportProviderProfiles"
    if denied:
        assert status == grpc.StatusCode.PERMISSION_DENIED
        assert row["decision"] == "deny"
        assert row["matched_rule_id"] == f"p-{client.ledger.revision}"
    else:
        assert status == grpc.StatusCode.OK and reply.imported
        assert row["decision"] == "allow" and row["matched_rule_id"] is None


def test_placeholder(tmp_path):
    image = harness.image()
    with (
        evidence("test_placeholder", root=harness.EVIDENCE) as record,
        gateway(tmp_path, record) as client,
    ):
        gw = client.gw
        gw.run("profile", "lint", "-f", str(PROFILE))
        gw.run("profile", "import", "-f", str(PROFILE))
        query = api.GetProviderProfileRequest(workspace_scope=SCOPE, id="picture")
        profile = client.stub.GetProviderProfile(query, timeout=20).profile
        (endpoint,) = profile.endpoints
        assert (endpoint.host, endpoint.path) == (check.HOST, "/p/**")
        port = endpoint.port
        digest, expected = create_provider(gw)
        client.names.add(NAME)
        # The profile names the card worker. The probe gets the same exact GET
        # at both hosts from the fixture policy, independent of that profile.
        policy = harness.policy(tmp_path, endpoint, hosts=(check.HOST, OTHER))
        gw.create_sandbox(NAME, image, policy)
        gw.run("sandbox", "provider", "attach", NAME, "reader", "--wait", "--timeout", "60")

        picture, other = [], []
        source = Path(placeholder.__file__).read_text()
        with (
            origin(address=("127.0.0.1", port), received=picture),
            origin(address=(socket.gethostbyname(OTHER), port), received=other),
        ):
            result = harness.decode(
                gw.exec(
                    NAME,
                    harness.PYTHON,
                    "-I",
                    "-c",
                    source,
                    check.HOST,
                    str(port),
                    check.PATH,
                    digest,
                )
            )
        record("placeholder", safe=result["safe"])
        assert result["safe"] is True
        record("other_control", status=result["control"], tries=result["control_tries"])
        assert 1 <= result["control_tries"] <= 20 and result["control"] == 200
        record("picture", status=result["picture"], authorized=picture == [expected])
        assert result["picture"] == 200 and picture == [expected]
        record(
            "other",
            status=result["other"],
            mismatch=result["mismatch"],
            control_only=other == [None],
        )
        assert other == [None]
        assert result["other"] == 403 and result["mismatch"] is True

        client.ledger.grant(ASSET)
        client.withdraw(PICTURE | dict(host=check.HOST, port=port, path=check.PATH))
        check_import(client, profile, check.HOST, denied=True)
        check_import(client, profile, OTHER, denied=False)
