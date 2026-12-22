"""Offline controls for the live workshop's decision and release checks."""

import json
import os
import secrets

import pytest

from tests.evidence import test_facts as saved
from tests.live import test_live_workshop as workshop
from tests.picture.wsgi import ASSET, counters, request


def test_matched_refusals(tmp_path):
    revision = saved.DECISION["ledger_revision"]
    records = saved.guarded(
        tmp_path,
        saved.LOAD,
        saved.OPEN_PICTURE,
        saved.DENIED_GET,
        boxes=[saved.BOX],
        decision=saved.DECISION | {"matched_rule_id": f"p-{revision}"},
    )
    fetch = saved.facts.fetch(records, **saved.FETCH)
    grant = saved.grant(records)
    assert (fetch.status, grant.status) == ("denied", "refused")
    rows = [
        {"event": "takeback.committed"},
        {"event": "policy.loaded", "helper": saved.HELPER},
        {"event": "fetch.denied", "helper": saved.HELPER, "evidence": fetch.evidence},
        {"event": "regrant.refused", "helper": saved.HELPER, "evidence": grant.evidence},
    ]

    def check():
        workshop.check_refusals(rows, saved.HELPER, saved.BOX, saved.HOST, saved.PATH, revision)

    check()
    for target, field, wrong in (
        (fetch.evidence, "deny", {"event": "connection_error"}),
        (fetch.evidence["deny"], "path", "/p/other"),
        (fetch.evidence["deny"], "origin", "app"),
        (fetch.evidence["deny"], "time_ms", fetch.evidence["load"]["time_ms"]),
        (grant.evidence["guard"], "decision", "allow"),
        (grant.evidence["guard"], "matched_rule_id", "other"),
        (grant.evidence["guard"], "joined", False),
        (grant.evidence["gateway"], "request_id", "other"),
        (grant.evidence["gateway"], "status_detail", "unavailable"),
    ):
        original = target[field]
        target[field] = wrong
        with pytest.raises(AssertionError):
            check()
        target[field] = original
    rows.append({"event": "policy.loaded", "helper": saved.HELPER})
    with pytest.raises(AssertionError):
        check()


def test_every_replacement_needs_its_own_pass():
    row = dict(status="passed", release_check=True, replacement_version_id=9)
    receipt = dict(N=1, rows=[row])
    workshop.check_rebuilds(receipt)
    for bad in ([], [row | {"release_check": False}], [row | {"status": "pending"}]):
        with pytest.raises(AssertionError):
            workshop.check_rebuilds(receipt | {"rows": bad})


def test_public_picture_route_never_forwards_admin_requests(tmp_path, monkeypatch):
    from services.picture.server import PictureApp
    from tests.api.test_images import PNG
    from tests.live.workshop_origin import picture_gets

    token = secrets.token_urlsafe()
    monkeypatch.setenv("PICTURE_ADMIN_TOKEN", token)
    origin = PictureApp(tmp_path)
    origin.put(ASSET, PNG)
    public = picture_gets(origin)
    assert request(public, f"/p/{ASSET}", helper="helper-1") == [PNG]
    assert counters(origin, token)["helpers"]["helper-1"]["completed"] == 1
    request(public, f"/p/{ASSET}", 404, method="POST")
    request(public, f"/admin/{ASSET}/counters", 404, auth=token)
    request(public, f"/admin/{ASSET}/purge", 404, method="POST", auth=token)
    assert request(public, f"/p/{ASSET}", helper="helper-1") == [PNG]


def test_runner_uses_fresh_local_settings(tmp_path, monkeypatch):
    from services.api.session import Sessions
    from services.workshop.live import LiveSettings
    from tests.live.workshop_origin import configure

    for name in ("SAY_UNCHEESE_SESSION_KEY", "PICTURE_ADMIN_TOKEN", "REQUESTY_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SAY_UNCHEESE_MODEL_ROUTE", "ollama")
    monkeypatch.setenv("SAY_UNCHEESE_LOCAL_MODEL", "granite4:micro")
    monkeypatch.setenv("SAY_UNCHEESE_PICTURE_HOST", saved.HOST)
    configure(monkeypatch, tmp_path)
    settings = LiveSettings.from_env()
    assert settings.model_route.provider_id == "ollama" and not settings.model_route.auth_env
    assert settings.model_route.model == "granite4:micro" and not settings.fallbacks
    assert settings.admin.base_url == "http://127.0.0.1:8090"
    assert settings.config.origin_root == (tmp_path / "origin").resolve()
    assert settings.config.evidence_root == (tmp_path / "evidence").resolve()
    assert Sessions.from_env() and os.environ["SAY_UNCHEESE_ENVIRONMENT"] == "live"
    assert "REQUESTY_API_KEY" not in os.environ


def test_local_model_needs_a_chat_request(tmp_path):
    log = tmp_path / "model-requests.jsonl"
    chat = dict(method="POST", path="/api/chat", verdict="pass", body_bytes=100)
    log.write_text(json.dumps(chat))
    assert workshop.local_chats(log) == [chat]
    for bad in ({"method": "GET"}, {"path": "/api/show"}, {"verdict": "upstream_error"}):
        log.write_text(json.dumps(chat | bad))
        with pytest.raises(AssertionError):
            workshop.local_chats(log)
