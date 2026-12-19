"""The server entry point always requires the live environment."""

import secrets

import pytest


@pytest.mark.parametrize("mode", [None, "fake", "test", ""])
def test_refuse_missing_live_mode(monkeypatch, mode):
    from services.api.__main__ import build_app

    if mode is None:
        monkeypatch.delenv("SAY_UNCHEESE_ENVIRONMENT", raising=False)
    else:
        monkeypatch.setenv("SAY_UNCHEESE_ENVIRONMENT", mode)
    with pytest.raises(ValueError, match="SAY_UNCHEESE_ENVIRONMENT"):
        build_app()


def test_live_factory_and_shutdown(monkeypatch, tmp_path):
    from services.api.__main__ import build_app, shutdown
    from services.workshop.live import LiveEnvironment
    from tests.api.test_app import workshop

    for key, value in {
        "ENVIRONMENT": "live",
        "ORIGIN_ROOT": str(tmp_path / "origin"),
        "EVIDENCE_ROOT": str(tmp_path / "evidence"),
        "PICTURE_ADMIN": "http://127.0.0.1:8090",
        "PICTURE_TOKEN_ENV": "PRIVATE_ADMIN",
        "PICTURE_HOST": "pictures.example.org",
        "BACKGROUND_HOST": "backgrounds.example.org",
        "PAGE_ORIGIN": "https://page.example.org",
        "HELPER_COUNT": "2",
        "SESSION_KEY": secrets.token_urlsafe(32),
    }.items():
        monkeypatch.setenv("SAY_UNCHEESE_" + key, value)
    monkeypatch.setenv("PRIVATE_ADMIN", secrets.token_urlsafe())
    app = build_app()
    try:
        base, _ = workshop(app)
        room = app.service._room(base.split("/")[-1])
        assert isinstance(room.env, LiveEnvironment)
        assert room.expected == ["helper-1", "helper-2"]
        assert room.env.gateway.guard_ledger == room.path
        assert app.page_origins == ("https://page.example.org",)
    finally:
        shutdown(app)
    assert app.service.numbers()["workshops_open"] == 0
