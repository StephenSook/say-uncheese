"""OS02 checks that need neither Docker nor a listening socket."""

import hashlib
import json
import socket
from io import BytesIO
from unittest.mock import Mock, patch

import grpc
import pytest
import yaml

from services.guard.gen import openshell_pb2 as api
from tests.egress import check, harness, placeholder
from tests.egress.test_egress import Origin
from tests.live.gateway_fixture import SCOPE, WORKER

KEY = "PICTURE_READ_KEY"
VALUE = "openshell:resolve:env:v12_PICTURE_READ_KEY"
SAMPLE = "ab" * 16
DIGEST = hashlib.sha256(SAMPLE.encode()).hexdigest()
AUTH = hashlib.sha256(f"Bearer {SAMPLE}".encode()).hexdigest()


def test_picture_profile():
    profile = yaml.safe_load((harness.ROOT / "providers/picture.yaml").read_bytes())
    assert profile["id"] == "picture" and profile["display_name"]
    assert profile["category"] == "data"
    assert profile["binaries"] == [WORKER]
    (key,) = profile["credentials"]
    assert key["name"] and key["required"] is True and key["env_vars"] == [KEY]
    assert (key["auth_style"], key["header_name"].lower()) == ("bearer", "authorization")
    assert profile["endpoints"] == [
        dict(
            host=check.HOST,
            port=18001,
            path="/p/**",
            protocol="rest",
            enforcement="enforce",
            access="read-only",
        )
    ]


def test_policy_only_adds_the_two_fixture_gets(tmp_path):
    endpoint = api.ProviderProfile().endpoints.add(host=check.HOST, port=18001)
    path = harness.policy(tmp_path, endpoint, hosts=(check.HOST, "other.test"))
    policy = yaml.safe_load(path.read_bytes())
    fixture = policy["network_policies"].pop("picture_fixture")
    assert policy == yaml.safe_load(harness.BASE.read_bytes())
    assert fixture["binaries"] == [{"path": harness.PYTHON}]
    assert fixture["endpoints"] == [
        dict(
            host=host,
            port=18001,
            protocol="rest",
            enforcement="enforce",
            rules=[{"allow": {"method": "GET", "path": check.PATH}}],
        )
        for host in (check.HOST, "other.test")
    ]


@pytest.mark.parametrize("value", [VALUE, "openshell:resolve:env:PICTURE_READ_KEY"])
def test_placeholder_and_embedded_leak(value):
    from tests.egress.placeholder import safe_environment

    assert safe_environment({KEY: value}, DIGEST)
    for extra in ({"OTHER": "ff" + SAMPLE + "aa"}, {SAMPLE: "hidden"}):
        assert not safe_environment({KEY: value, **extra}, DIGEST)
    for wrong in ("", SAMPLE, VALUE + "_OTHER", VALUE.replace("v12_", "v_")):
        assert not safe_environment({KEY: wrong}, DIGEST)


def test_origin_only_records_header_digests(capsys):
    received = []
    server = Mock(server_port=18001, received=received)
    for header in ("", f"Authorization: Bearer {SAMPLE}\r\n"):
        stream = Mock()
        wire = f"GET /p/fixture HTTP/1.0\r\nHost: other.test:18001\r\n{header}\r\n"
        stream.makefile.return_value = BytesIO(wire.encode())
        Origin(stream, ("127.0.0.1", 0), server)
    assert received == [None, AUTH]
    assert capsys.readouterr() == ("", "")


def test_probe_stops_before_network_on_leak(monkeypatch, capsys):
    from tests.egress import placeholder

    monkeypatch.setenv(KEY, VALUE)
    monkeypatch.setenv("OTHER", "prefix" + SAMPLE)
    with (
        patch("http.client.HTTPConnection") as connect,
        patch.object(placeholder, "wait_for_name") as wait,
    ):
        placeholder.main(check.HOST, 18001, check.PATH, DIGEST)
        connect.assert_not_called()
        wait.assert_not_called()
    assert json.loads(capsys.readouterr().out) == {"safe": False}


def test_probe_control_and_both_requests(monkeypatch, capsys):
    from tests.egress import placeholder

    monkeypatch.setenv(KEY, VALUE)
    with (
        patch.object(placeholder, "get") as get,
        patch.object(placeholder, "wait_for_name", return_value=3) as wait,
    ):
        get.side_effect = [(200, False), (200, False), (403, True)]
        placeholder.main(check.HOST, 18001, check.PATH, DIGEST)
        wait.assert_called_once_with("other.test")
        assert [call.args for call in get.call_args_list] == [
            ("other.test", 18001, check.PATH, None),
            (check.HOST, 18001, check.PATH, VALUE),
            ("other.test", 18001, check.PATH, VALUE),
        ]
    assert json.loads(capsys.readouterr().out) == {
        "safe": True,
        "control_tries": 3,
        "control": 200,
        "picture": 200,
        "other": 403,
        "mismatch": True,
    }


def test_probe_stops_on_failed_control(monkeypatch, capsys):
    from tests.egress import placeholder

    monkeypatch.setenv(KEY, VALUE)
    with (
        patch.object(placeholder, "get", return_value=(403, True)) as get,
        patch.object(placeholder, "wait_for_name", return_value=1),
    ):
        placeholder.main(check.HOST, 18001, check.PATH, DIGEST)
        get.assert_called_once_with("other.test", 18001, check.PATH, None)
    assert json.loads(capsys.readouterr().out) == {"safe": True, "control_tries": 1, "control": 403}


def test_create_passes_value_only_in_child_environment(capsys):
    from tests.live.test_placeholder import create_provider

    gw = Mock(cli="openshell", name="test")
    gw.env.return_value = {"HOME": "/private"}
    with patch("secrets.token_hex", return_value=SAMPLE) as random, patch("subprocess.run") as run:
        run.return_value = Mock(returncode=0)
        assert create_provider(gw) == (DIGEST, AUTH)
        random.assert_called_once_with(16)
        args, kwargs = run.call_args
        assert args[0][-2:] == ["--credential", KEY]
        assert SAMPLE not in str(args)
        assert kwargs["env"] == {"HOME": "/private", KEY: SAMPLE}
        run.return_value = Mock(returncode=1, stdout=SAMPLE, stderr=SAMPLE)
        with pytest.raises(RuntimeError) as err:
            create_provider(gw)
        assert SAMPLE not in str(err.value)
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize(
    "reason", ["credential_endpoint_mismatch", "credential_placement_mismatch"]
)
def test_probe_checks_response_and_sends_only_placeholder(reason, monkeypatch, capsys):
    from tests.egress import placeholder

    monkeypatch.setenv(KEY, VALUE)
    with patch("http.client.HTTPConnection") as connect:
        response = connect.return_value.getresponse.return_value
        response.status = 403
        response.read.return_value = json.dumps({"error": reason, "detail": SAMPLE}).encode()
        assert placeholder.get("other.test", 18001, check.PATH, VALUE) == (
            403,
            reason == "credential_endpoint_mismatch",
        )
        connect.return_value.request.assert_called_once_with(
            "GET", check.PATH, headers={"Authorization": f"Bearer {VALUE}"}
        )
    assert capsys.readouterr() == ("", "")


def test_guard_import_requires_the_matching_withdrawal(tmp_path):
    from tests.live.test_placeholder import check_import

    client = Mock()
    client.ledger.revision = 5
    client.gw.decisions_since = (tmp_path, 0)
    profile = api.ProviderProfile(
        id="picture", resource_version=1, scope="workspace", source="user"
    )
    profile.endpoints.add(host=check.HOST, port=18001, path="/p/**")
    row = dict(binding_id="validate-ImportProviderProfiles", decision="deny", matched_rule_id="p-5")
    client.decisions.return_value = [row]
    with patch("tests.live.test_placeholder.call") as call:
        call.return_value = grpc.StatusCode.PERMISSION_DENIED, None
        check_import(client, profile, check.HOST, denied=True)
        request = call.call_args.args[1]
        assert request.workspace_scope == SCOPE
        (item,) = request.profiles
        assert item.profile.id != "picture" and not item.profile.resource_version
        assert item.profile.endpoints == profile.endpoints
        row["matched_rule_id"] = None
        with pytest.raises(AssertionError):
            check_import(client, profile, check.HOST, denied=True)
        row["decision"] = "allow"
        reply = api.ImportProviderProfilesResponse(imported=True)
        call.return_value = grpc.StatusCode.OK, reply
        check_import(client, profile, "other.test", denied=False)
        (other,) = call.call_args.args[1].profiles
        assert other.profile.endpoints[0].host == "other.test"
        assert profile.endpoints[0].host == check.HOST
        reply.imported = False
        with pytest.raises(AssertionError):
            check_import(client, profile, "other.test", denied=False)


def _lookups(monkeypatch, failures):
    calls = []

    def fake(host, port):
        calls.append(host)
        if len(calls) <= failures:
            raise socket.gaierror(-2, "Name or service not known")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("172.17.0.1", 0))]

    monkeypatch.setattr(placeholder.socket, "getaddrinfo", fake)
    monkeypatch.setattr(placeholder.time, "sleep", lambda seconds: None)
    return calls


def test_name_that_resolves_at_once_takes_one_try(monkeypatch):
    calls = _lookups(monkeypatch, failures=0)
    assert placeholder.wait_for_name("other.test") == 1
    assert calls == ["other.test"]


def test_name_that_resolves_after_a_reload_reports_the_try(monkeypatch):
    calls = _lookups(monkeypatch, failures=3)
    assert placeholder.wait_for_name("other.test") == 4
    assert len(calls) == 4


def test_name_that_never_resolves_still_fails(monkeypatch):
    calls = _lookups(monkeypatch, failures=99)
    with pytest.raises(socket.gaierror):
        placeholder.wait_for_name("other.test")
    assert len(calls) == 20
