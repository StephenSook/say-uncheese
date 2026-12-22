"""Check both hosting policies and the offline command paths."""

import hashlib
import importlib.util
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    "command",
    [
        ["gen_front_config.py", "--check"],
        ["gen_front_config.py", "--selftest"],
        ["check_front.py", "--selftest"],
    ],
)
def test_front_command(command):
    result = subprocess.run([sys.executable, "-B", "-I", "scripts/" + command[0], *command[1:]])
    assert result.returncode == 0


@pytest.mark.parametrize(
    "fault",
    [
        "changed asset hash",
        "missing asset (404)",
        "changed manifest hash",
        "extra manifest path",
        "missing manifest path",
    ],
)
def test_asset_selftest(fault, capsys):
    from scripts import check_front as front

    assert front.selftest() == 0
    assert f"selftest: {fault} returned 1 as expected" in capsys.readouterr().out.splitlines()


def test_same_policy_except_for_the_embed():
    config = tomllib.loads(Path("deploy/front.toml").read_text())
    main = json.loads(Path("vercel.json").read_text())
    mirror = tomllib.loads(Path("netlify.toml").read_text())
    assert main["outputDirectory"] == mirror["build"]["publish"] == "web/dist"
    assert main["buildCommand"] == mirror["build"]["command"]
    assert "npm ci && npm run build" in main["buildCommand"]
    assert main["rewrites"] == [{"source": "/(.*)", "destination": "/index.html"}]
    assert mirror["redirects"] == [{"from": "/*", "to": "/index.html", "status": 200}]
    headers = {
        rule["source"].replace("(.*)", "*"): {h["key"]: h["value"] for h in rule["headers"]}
        for rule in main["headers"]
    }
    other = {rule["for"]: rule["values"] for rule in mirror["headers"]}
    csp = headers["/*"].pop("Content-Security-Policy")
    assert other["/*"].pop("Content-Security-Policy") == csp + " https://dev.to"
    assert headers == other
    assert headers["/*"] == {
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    }
    api = config["api_origin"]
    assert csp.split("; ") == [
        "default-src 'self'",
        f"connect-src 'self' {api}",
        f"img-src 'self' data: blob: {api}",
        "script-src 'self' 'wasm-unsafe-eval'",
        "style-src 'self'",
        "object-src 'none'",
        "base-uri 'none'",
        "form-action 'self'",
        "frame-ancestors 'self'",
    ]
    for path in ("/", "/index.html"):
        assert headers[path]["Cache-Control"] == "no-cache"
    for path in ("/front.json", "/front-manifest.json"):
        assert headers[path]["Cache-Control"] == "no-store"
    assert headers["/assets/*"]["Cache-Control"] == "public, max-age=31536000, immutable"


def test_prebuilt_routes(tmp_path):
    out = tmp_path / "config.json"
    subprocess.run(
        [sys.executable, "-B", "-I", "scripts/gen_front_config.py", "--prebuilt", out],
        check=True,
    )
    config = json.loads(out.read_text())
    assert config["version"] == 3
    assert config["routes"][-2:] == [
        {"handle": "filesystem"},
        {"src": "/(.*)", "dest": "/index.html"},
    ]
    for rule, route in zip(
        json.loads(Path("vercel.json").read_text())["headers"], config["routes"][:-2], strict=True
    ):
        assert route["continue"]
        assert route["headers"] == {h["key"]: h["value"] for h in rule["headers"]}
        assert route["src"] == rule["source"].replace(".", r"\.").replace(r"(\.*)", "(.*)")


def hashes(files):
    return {name: hashlib.sha256(data).hexdigest() for name, data in sorted(files.items())}


@pytest.mark.parametrize("fault", ["missing", "changed", "extra", "omitted", "digest", "index"])
def test_public_assets(tmp_path, monkeypatch, fault):
    from scripts import check_front as front

    monkeypatch.chdir(tmp_path)
    root = Path("web/dist")
    (root / "assets").mkdir(parents=True)
    sha = "a" * 40
    files = {
        "front.json": json.dumps({"sha": sha, "build": "release"}).encode(),
        "index.html": b'<meta name="say-uncheese-build" content="release">',
        "assets/app.js": b"original",
    }
    for name, data in files.items():
        (root / name).write_bytes(data)
    manifest = hashes(files)
    (root / "front-manifest.json").write_text(json.dumps(manifest))
    served = {"/" + name: data for name, data in files.items()}
    served["/"] = files["index.html"]

    def fetch(base, path, mirror, **kwargs):
        if path == "/front-manifest.json":
            return json.dumps(manifest).encode()
        if path not in served:
            raise ValueError("HTTP 404")
        return served[path]

    monkeypatch.setattr(front, "fetch", fetch)
    args = [front.CONFIG["vercel_url"], "--sha", sha, "--build", "release"]
    assert front.main(args) == 0
    if fault == "missing":
        del served["/assets/app.js"]
    elif fault == "changed":
        served["/assets/app.js"] = b"modified"
    elif fault == "index":
        served["/index.html"] += b"!"
    elif fault == "extra":
        manifest["extra"] = "a" * 64
    elif fault == "omitted":
        del manifest["assets/app.js"]
    else:
        manifest["assets/app.js"] = "a" * 64
    assert front.main(args) == 1


def test_generate_manifest(tmp_path):
    dist = tmp_path / "web/dist"
    (dist / "assets").mkdir(parents=True)
    files = {"index.html": b"html", "front.json": b"{}", "assets/script.js": b"abc"}
    for name, data in files.items():
        (dist / name).write_bytes(data)
    manifest = dist / "front-manifest.json"
    manifest.write_text("old")
    script = Path("scripts/check_front.py").resolve()
    subprocess.run(
        [sys.executable, "-B", "-I", script, "--write-manifest"], cwd=tmp_path, check=True
    )
    result = json.loads(manifest.read_bytes())
    assert result == hashes(files)
    assert list(result) == sorted(files)


def test_repair_requires_identical_files(tmp_path, monkeypatch):
    from scripts import check_front as front

    sha = "a" * 40
    stamp = tmp_path / "front.json"
    stamp.write_text(json.dumps({"sha": sha, "build": "local"}))
    page = tmp_path / "index.html"
    page.write_text('<meta name="say-uncheese-build" content="local">')
    asset = tmp_path / "app.js"
    asset.write_bytes(b"local bytes")
    served = {
        "/front.json": json.dumps({"sha": sha, "build": "remote"}).encode(),
        "/": page.read_bytes().replace(b"local", b"remote"),
        "/app.js": b"different",
    }
    served["/index.html"] = served["/"]
    manifest = tmp_path / "front-manifest.json"
    manifest.write_text(json.dumps(hashes({f.name: f.read_bytes() for f in (asset, stamp, page)})))
    remote = hashes(
        {
            "app.js": asset.read_bytes(),
            "front.json": served["/front.json"],
            "index.html": served["/"],
        }
    )
    served["/front-manifest.json"] = json.dumps(remote).encode()
    monkeypatch.setattr(front, "fetch", lambda base, path, mirror, **kw: served[path])
    base = front.CONFIG["netlify_url"]
    with pytest.raises(ValueError, match="app.js"):
        front.check(base, sha, repair=tmp_path)
    assert json.loads(stamp.read_bytes())["build"] == "local"
    served["/app.js"] = asset.read_bytes()
    served["/front-manifest.json"] = json.dumps({**remote, "extra": "a" * 64}).encode()
    with pytest.raises(ValueError, match="manifest"):
        front.check(base, sha, repair=tmp_path)
    assert json.loads(stamp.read_bytes())["build"] == "local"
    served["/front-manifest.json"] = json.dumps(remote).encode()
    assert front.check(base, sha, repair=tmp_path) == "remote"
    assert json.loads(manifest.read_bytes()) == remote
    assert stamp.read_bytes() == served["/front.json"]
    assert page.read_bytes() == served["/"]


def test_check_detects_stale_build_of_same_commit(monkeypatch):
    from scripts import check_front as front

    monkeypatch.setattr(front, "check", lambda *a, **kw: "stale")
    assert front.main(["https://test.invalid", "--sha", "a" * 40, "--build", "new"]) == 1


def test_deploy_guide_matches_the_hosts():
    config = tomllib.loads(Path("deploy/front.toml").read_text())
    guide = Path("docs/DEPLOY.md").read_text()
    for key in ("vercel_project", "vercel_team", "vercel_url", "netlify_site", "netlify_url"):
        assert config[key] in guide
    assert f"{config['monthly_cap']} production deploys" in guide
    assert "only `HOME` and the npm cache" in guide and "not a sandbox" in guide
    # Releases use the CLIs already signed in on the owner's machine. No deploy token exists.
    for name in ("NETLIFY_AUTH_TOKEN", "VERCEL_TOKEN"):
        assert name not in guide


def front_settings(tmp_path, monkeypatch, cap):
    """The config loader, reading a copy of deploy/front.toml with another cap."""
    spec = importlib.util.spec_from_file_location("gen_front_config", "scripts/gen_front_config.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    text = Path("deploy/front.toml").read_text()
    changed = re.sub(r"(?m)^monthly_cap = \d+$", f"monthly_cap = {cap}", text)
    assert changed != text or f"monthly_cap = {cap}" in text
    (tmp_path / "deploy").mkdir()
    (tmp_path / "deploy/front.toml").write_text(changed)
    monkeypatch.setattr(module, "ROOT", tmp_path)
    return module.settings


@pytest.mark.parametrize(("cap", "allowed"), [(1, True), (30, True), (0, False), (31, False)])
def test_mirror_cap_stays_bounded(tmp_path, monkeypatch, cap, allowed):
    # The mirror spends Netlify credits on every production deploy. The cap still stops a
    # release loop, with room for the deploys left before judging ends.
    settings = front_settings(tmp_path, monkeypatch, cap)
    if allowed:
        assert settings()["monthly_cap"] == cap
    else:
        with pytest.raises(ValueError, match="monthly limit"):
            settings()
