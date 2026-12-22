"""Check the template and the routes Caddy builds from it."""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote

import pytest

from services.api.routes import ROUTES

DEPLOY = Path(__file__).resolve().parents[1]
HOST = "worker.invalid"
SITES = {"pictures": ("p", 8090), "backgrounds": ("b", 8092)}
BARE_SITE = """{
\tauto_https disable_redirects
}

worker.invalid:443 {
\tencode gzip
\t@owner path_regexp owner PATTERN
\thandle @owner {
\t\trespond 404
\t}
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


def test_bare_site(rendered):
    from deploy.tests import caddy_behaviour as check

    body = rendered.split(f"\n{HOST}:443 {{\n")[1].split("\n}")[0]
    matcher = re.search(r"@owner path_regexp owner (\S+)", body)
    assert matcher, "Missing owner refusal before the bare proxy"
    assert rendered.startswith(BARE_SITE.replace("PATTERN", matcher[1]))
    assert rendered.count("\n}") == 5
    pattern = re.compile(matcher[1])
    for _, path in check.OWNER_DENIED:
        assert pattern.search(unquote(path.split("?")[0])), path
    for _, path in check.api_cases()[0]:
        assert not pattern.search(path.split("?")[0]), path


def test_owner_docs_cover_all_sites():
    docs = (DEPLOY.parent / "docs/API.md").read_text()
    paragraph = docs.split("## Owner photos")[1].strip().split("\n\n")[0]
    for prefix in ("", "api.", "pictures.", "backgrounds."):
        assert f"`{prefix}${{VM_HOST}}`" in paragraph
    assert "loopback" in paragraph and "404" in paragraph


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
    if os.environ.get("SAY_UNCHEESE_REQUIRE_CADDY") != "1" and not shutil.which("caddy"):
        return
    try:
        check_adapted_routes(rendered)
    except FileNotFoundError:
        pytest.fail("SAY_UNCHEESE_REQUIRE_CADDY=1 requires caddy on PATH")


def test_required_caddy_missing(rendered, monkeypatch, tmp_path):
    monkeypatch.setenv("SAY_UNCHEESE_REQUIRE_CADDY", "1")
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(pytest.fail.Exception, match="caddy"):
        check_if_available(rendered)


def test_provision_runs_adapter(rendered, tmp_path, monkeypatch):
    caddy = tmp_path / "caddy"
    caddy.write_text(
        "#!/bin/sh\n"
        'printf "%s\\n" "$@" > "$0.args"\n'
        'cat > "$0.input"\n'
        """echo '{"apps":{"http":{"servers":{}}}}'\n"""
    )
    caddy.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.delenv("SAY_UNCHEESE_REQUIRE_CADDY", raising=False)
    for required in (False, True):
        if required:
            # The CI path must try the executable even without optional discovery.
            monkeypatch.setenv("SAY_UNCHEESE_REQUIRE_CADDY", "1")
            monkeypatch.setattr(shutil, "which", lambda _: None)
        # Empty servers must reach the route assertions.
        with pytest.raises(AssertionError, match="unexpected proxy routes"):
            test_provision_render(rendered, tmp_path)
        args = tmp_path / "caddy.args"
        assert args.read_text().splitlines() == ["adapt", "--config", "-", "--adapter", "caddyfile"]
        assert (tmp_path / "caddy.input").read_text() == rendered
        args.unlink()
        (tmp_path / "caddy.input").unlink()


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
        ], f"unexpected proxy routes for {site}"
        assert fallback == [404]


def test_api_matches_routes_exactly(rendered):
    body = rendered.split(f"api.{HOST}:443 {{\n")[1].split("\n}")[0]
    actual = [line.strip() for line in body.splitlines() if line.strip()]
    expected = ["header {", "-Server", 'Strict-Transport-Security "max-age=31536000"', "}"]
    groups = {"post": [], "get": [], "events": []}
    for route in ROUTES:
        key = "events" if route.handler == "_events" else route.method.lower()
        assert key != "events" or route.method == "GET"
        path = route.path.replace(".", "[.]").replace("{id}", "[A-Za-z0-9_-]{16,64}")
        groups[key].append(path.replace("{card}", "[A-Za-z0-9_-]{1,64}"))

    def match(name, paths):
        pattern = "^(" + "|".join(paths) + ")$"
        return [
            f"path_regexp {name} {pattern}",
            "expression `{http.request.orig_uri}.matches('^/[A-Za-z0-9_-]+"
            "([.][a-z]+)?(/[A-Za-z0-9_-]+)*([?].*)?$')`",
        ]

    for name, paths in groups.items():
        method = "GET" if name == "events" else name.upper()
        expected.extend([f"@{name} {{", f"method {method}", *match(name, paths), "}"])
    for method, paths in [("POST", groups["post"]), ("GET", groups["get"] + groups["events"])]:
        expected.extend(
            [
                f"@preflight{method} {{",
                "method OPTIONS",
                "header Origin https://say-uncheese-web.vercel.app",
                "header Origin https://say-uncheese.netlify.app",
                f"header Access-Control-Request-Method {method}",
                *match("preflight" + method, paths),
                "}",
            ]
        )
    expected.append("route {")
    for method in ("POST", "GET"):
        expected.extend(
            [
                f"handle @preflight{method} {{",
                "header Access-Control-Allow-Origin {http.request.header.Origin}",
                f"header Access-Control-Allow-Methods {method}",
                'header Access-Control-Allow-Headers "Authorization, Content-Type"',
                'header Vary "Origin, Access-Control-Request-Method"',
                "respond 204",
                "}",
            ]
        )
    for name in groups:
        expected.extend([f"reverse_proxy @{name} 127.0.0.1:8080 {{", "header_up -X-Forwarded-*"])
        if name == "events":
            expected.append("flush_interval -1")
        expected.append("}")
    assert actual == expected + ["respond 404", "}"]
