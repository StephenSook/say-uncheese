"""Keep public operations and their authentication aligned with the WSGI table."""

import json
import re
from pathlib import Path

import pytest

from services.api.events import EVENT_NAMES, EventLog
from services.api.routes import API_ROUTES

FILE = Path(__file__).resolve().parents[2] / "schema" / "openapi.json"
SENDER_CASES = [
    ("x", True),
    ("  Ana  ", True),
    (" " * 40 + "x" * 40, True),
    ("Zoë", True),
    ("名前", True),
    ("", False),
    (" ", False),
    (" " * 41 + "x" * 40, False),
    ("x" * 41, False),
    ("a\tb", False),
    ("a\u00a0b", False),
    ("a\u200bb", False),
    ("\u007f", False),
    ("a\u2028b", False),
    ("a\u0085b", False),
    ("a\u00adb", False),
    ("a\u1680b", False),
    ("a\u180eb", False),
    ("a\u2064b", False),
    ("a\u3000b", False),
    ("a\ufeffb", False),
]


def contract():
    spec = json.loads(FILE.read_text(encoding="utf-8"))
    assert re.fullmatch(r"3\.1\.\d+", spec["openapi"])
    return spec


def test_exact_operations():
    spec = contract()
    actual = {
        (method.upper(), path)
        for path, item in spec["paths"].items()
        for method in item
        if method not in {"parameters", "description", "summary", "servers"}
    }
    expected = {(route.method, route.path) for route in API_ROUTES}
    assert len(expected) == len(API_ROUTES) > 0
    expected.update(("OPTIONS", route.path) for route in API_ROUTES)
    assert actual == expected


def test_preflight_operations():
    paths = contract()["paths"]
    for route in API_ROUTES:
        item = paths[route.path]
        primary = item[route.method.lower()]
        options = item["options"]
        assert options["operationId"] == primary["operationId"] + "Preflight"
        assert options["summary"] == "Answer a CORS preflight"
        assert options["security"] == []
        assert options.get("parameters", []) == [
            p for p in primary.get("parameters", []) if p["in"] == "path"
        ]
        expected = {
            "204": {"$ref": "#/components/responses/Preflight"},
            "403": {"$ref": "#/components/responses/Error403"},
        }
        if route.need in ("owner", "owner_token"):
            expected["404"] = {"$ref": "#/components/responses/Error404"}
        assert options["responses"] == expected


def test_operation_contracts():
    spec = contract()
    assert spec["components"]["securitySchemes"]["bearer"] == {"type": "http", "scheme": "bearer"}
    for route in API_ROUTES:
        operation = spec["paths"][route.path][route.method.lower()]
        scheme = "ownerToken" if route.need == "owner_token" else "bearer"
        assert operation["security"] == ([{scheme: []}] if route.need else [])
        params = operation.get("parameters", [])
        assert {p["name"] for p in params if p["in"] == "path" and p["required"]} == set(
            re.findall(r"{(\w+)}", route.path)
        )
        responses = operation["responses"]
        if route.need in ("owner", "owner_token"):
            assert "404" in responses
        elif route.need:
            assert {"401", "403"} <= responses.keys()
        if route.path.endswith("/photo"):
            assert set(operation["requestBody"]["content"]) == {"image/jpeg", "image/png"}
            assert {"400", "409"} <= responses.keys()
        elif route.method == "POST":
            media = "image/png" if route.path.endswith("/picture") else "application/json"
            assert media in operation["requestBody"]["content"]
            assert {"400", "411", "413", "415"} <= responses.keys()
        else:
            assert "requestBody" not in operation
        success = responses["201" if route.path.endswith("/workshops") else "200"]
        media = "application/json"
        if "{card}" in route.path:
            media = "image/png"
            assert "404" in responses
        if route.path.endswith("/events"):
            media = "application/x-ndjson"
            assert {p["name"] for p in params if p["in"] == "query"} == {"after", "wait"}
            schema = success["content"][media]["schema"]
            assert schema["type"] == "string"
            assert "one Event JSON object per line" in schema["description"]
            assert schema["x-item-schema"]["oneOf"] == [
                {"$ref": "#/components/schemas/Event"},
                {"$ref": "#/components/schemas/OwnerEvent"},
            ]
            assert "items" not in schema
        assert set(success["content"]) == {media}
        for code, response in responses.items():
            if int(code) >= 400:
                error = spec["components"]["responses"][response["$ref"].split("/")[-1]]
                schema = error["content"]["application/json"]["schema"]
                assert schema["$ref"] == "#/components/schemas/Error"


def test_event_and_error_schema():
    schemas = contract()["components"]["schemas"]
    event = schemas["Event"]
    assert set(event["required"]) == {"seq", "time", "name", "data"}
    assert set(event["properties"]["name"]["enum"]) == EVENT_NAMES
    assert event["properties"]["seq"] == {"type": "integer", "minimum": 1}
    assert event["properties"]["time"]["format"] == "date-time"
    assert event["properties"]["data"]["type"] == "object"
    assert set(schemas["Error"]["required"]) == {"error", "fix"}


@pytest.mark.parametrize("name", ["download.none_open", "card.none_unsent"])
def test_takeback_event_names(name):
    log = EventLog()
    log.append(name, {})
    [line] = log.stream(after=0, wait=0)
    assert json.loads(line)["name"] == name
    assert name in contract()["components"]["schemas"]["Event"]["properties"]["name"]["enum"]


def matches_sender_schema(name):
    sender = contract()["components"]["schemas"]["Create"]["properties"]["sender_name"]
    assert sender["maxLength"] == 80
    return re.fullmatch(sender["pattern"], name) is not None


@pytest.mark.parametrize("name,valid", SENDER_CASES)
def test_sender_schema(name, valid):
    assert matches_sender_schema(name) is valid


def test_path_schema():
    paths = contract()["paths"]
    for route in API_ROUTES:
        for param in paths[route.path][route.method.lower()].get("parameters", []):
            if param["in"] == "path":
                low = 16 if param["name"] == "id" else 1
                assert param["schema"]["pattern"] == rf"^[A-Za-z0-9_-]{{{low},64}}$"


def test_response_headers():
    responses = contract()["components"]["responses"]
    assert responses["Error405"]["headers"]["Allow"]["schema"]["type"] == "string"
    assert responses["Error401"]["headers"]["WWW-Authenticate"]["schema"]["const"] == "Bearer"
    retry = responses["Error503"]["headers"]["Retry-After"]
    assert retry["schema"]["minimum"] == 1
    assert retry["required"] is True
    assert "idle" in retry["description"]
    assert "busy" in responses["Error503"]["description"]


def test_approval_schema():
    spec = contract()
    operation = spec["paths"]["/v1/workshops/{id}/approve"]["post"]
    assert {"200", "404", "409"} <= operation["responses"].keys()
    body = operation["requestBody"]
    assert body["required"]
    ref = body["content"]["application/json"]["schema"]["$ref"]
    schema = spec["components"]["schemas"][ref.split("/")[-1]]
    assert schema["required"] == ["request"]
    assert schema["additionalProperties"] is False
    assert schema["properties"]["request"]["pattern"] == "^[A-Za-z0-9_-]{8,64}$"
    assert "access.requested" in EVENT_NAMES
