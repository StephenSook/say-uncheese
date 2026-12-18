"""Check the template and the routes Caddy builds from it."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[1]
HOST = "worker.invalid"
SITES = {"pictures": ("p", 8090), "backgrounds": ("b", 8092)}
ORIGINAL = """{
\tauto_https disable_redirects
}

worker.invalid:443 {
\tencode gzip
\treverse_proxy 127.0.0.1:8080
\theader {
\t\t-Server
\t\tStrict-Transport-Security "max-age=31536000"
\t}
}
"""


@pytest.fixture
def rendered():
    return (DEPLOY / "Caddyfile.tmpl").read_text().replace("${VM_HOST}", HOST)


def test_original_site(rendered):
    assert rendered.startswith(ORIGINAL)
    assert rendered.count("\n}") == 4


@pytest.mark.parametrize("site", SITES)
def test_public_routes(rendered, site):
    prefix, port = SITES[site]
    start = f"{site}.{HOST}:443 {{\n"
    assert rendered.count(start) == 1
    body = rendered.split(start)[1].split("\n}")[0]
    lines = [line.strip() for line in body.splitlines() if line.strip()]
    # Exact allowlist catches extra handlers, widened matches and an early fallback.
    assert lines == [
        "header {",
        "-Server",
        'Strict-Transport-Security "max-age=31536000"',
        "}",
        "@asset {",
        "method GET HEAD",
        f"path /{prefix}/*",
        f"expression `{{http.request.orig_uri}}.startsWith('/{prefix}/')`",
        "}",
        "@health {",
        "method GET",
        "path /health",
        "expression `{http.request.orig_uri.path} == '/health'`",
        "}",
        "@version {",
        "method GET",
        "path /version",
        "expression `{http.request.orig_uri.path} == '/version'`",
        "}",
        "route {",
        f"reverse_proxy @asset 127.0.0.1:{port} {{",
        "header_up -X-Forwarded-*",
        "}",
        f"reverse_proxy @health 127.0.0.1:{port} {{",
        "header_up -X-Forwarded-*",
        "}",
        f"reverse_proxy @version 127.0.0.1:{port} {{",
        "header_up -X-Forwarded-*",
        "}",
        "respond 404",
        "}",
    ]
    assert "/admin" not in body


def handlers(routes, inherited=None):
    for route in routes:
        match = dict(inherited or {})
        if "match" in route:
            [condition] = route["match"]
            match.update(condition)
        for handler in route["handle"]:
            if handler["handler"] == "subroute":
                yield from handlers(handler["routes"], match)
            else:
                yield match, handler


def test_provision_render(rendered, tmp_path):
    script = (DEPLOY / "provision.sh").read_text()
    block = script.split("trap cleanup_caddy EXIT\n")[1].split("chmod 0644")[0]
    subprocess.run(
        ["/bin/bash", "-eu", "-c", block],
        env={
            "PATH": str(Path(sys.executable).parent),
            "GITHUB_WORKSPACE": str(DEPLOY.parent),
            "VM_HOST": HOST,
            "work": str(tmp_path),
        },
        check=True,
    )
    assert (tmp_path / "Caddyfile").read_text() == rendered
    check_if_available(rendered)


def check_if_available(rendered):
    if shutil.which("caddy"):
        check_adapted_routes(rendered)
    elif os.environ.get("SAY_UNCHEESE_REQUIRE_CADDY") == "1":
        pytest.fail("SAY_UNCHEESE_REQUIRE_CADDY=1 requires caddy on PATH")


def test_required_caddy_missing(rendered, monkeypatch):
    monkeypatch.setenv("SAY_UNCHEESE_REQUIRE_CADDY", "1")
    monkeypatch.setattr(shutil, "which", lambda _: None)
    with pytest.raises(pytest.fail.Exception, match="caddy"):
        check_if_available(rendered)


def test_adapted_version_routes(rendered, monkeypatch):
    routes = []
    for site, (prefix, port) in SITES.items():
        host = {"host": [f"{site}.{HOST}"]}
        proxy = {"handler": "reverse_proxy", "upstreams": [{"dial": f"127.0.0.1:{port}"}]}
        for path in (f"/{prefix}/*", "/health", "/version"):
            methods = ["GET", "HEAD"] if path.endswith("*") else ["GET"]
            match = {**host, "method": methods, "path": [path]}
            routes.append({"match": [match], "handle": [proxy]})
        fallback = {"handler": "static_response", "status_code": 404}
        routes.append({"match": [host], "handle": [fallback]})

    def adapt(*args, **kwargs):
        servers = {"local": {"routes": routes}}
        output = json.dumps({"apps": {"http": {"servers": servers}}})
        return subprocess.CompletedProcess(args, 0, output)

    monkeypatch.setattr(subprocess, "run", adapt)
    check_adapted_routes(rendered)
    routes.pop(-2)
    with pytest.raises(AssertionError):
        check_adapted_routes(rendered)


def check_adapted_routes(rendered):
    result = subprocess.run(
        ["caddy", "adapt", "--config", "-", "--adapter", "caddyfile"],
        input=rendered,
        capture_output=True,
        text=True,
        check=True,
    )
    servers = json.loads(result.stdout)["apps"]["http"]["servers"]
    routes = [pair for server in servers.values() for pair in handlers(server["routes"])]
    for site, (prefix, port) in SITES.items():
        proxies = []
        fallback = []
        for match, handler in routes:
            if match.get("host") != [f"{site}.{HOST}"]:
                continue
            if handler["handler"] == "reverse_proxy":
                assert handler["upstreams"] == [{"dial": f"127.0.0.1:{port}"}]
                proxies.append((match["method"], match["path"]))
            elif handler["handler"] == "static_response":
                assert set(match) == {"host"}
                fallback.append(int(handler["status_code"]))
        assert proxies == [
            (["GET", "HEAD"], [f"/{prefix}/*"]),
            (["GET"], ["/health"]),
            (["GET"], ["/version"]),
        ]
        assert fallback == [404]
