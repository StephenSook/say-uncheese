"""Check workshop access with fresh keys and no network."""

import base64
import hashlib
import hmac
import json
import secrets
from unittest.mock import patch

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from services.api import session


def assert_status(verdict, expected):
    # Keep headers out of pytest's assertion output when a check fails.
    assert verdict.status == expected


def test_short_key_names_fix_without_disclosing_key():
    short = secrets.token_hex(15)
    with pytest.raises(ValueError) as error:
        session.Sessions(short.encode())
    message = str(error.value)
    assert "32 bytes" in message
    if short in message:
        pytest.fail("Key in constructor error")


def test_missing_env_key(monkeypatch):
    name = "SAY_UNCHEESE_SESSION_KEY"
    monkeypatch.delenv(name, raising=False)
    with pytest.raises(ValueError) as error:
        session.Sessions.from_env()
    assert name in str(error.value)


@pytest.mark.parametrize("malformed", [False, True], ids=["short", "malformed"])
def test_bad_env_key_is_private(monkeypatch, malformed):
    name = "TEST_SESSION_KEY"
    raw = secrets.token_hex(15 if not malformed else 20)
    value = base64.urlsafe_b64encode(raw.encode()).decode()
    if malformed:
        value = "!" + value
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError) as error:
        session.Sessions.from_env(name)
    message = str(error.value)
    if value in message or raw in message:
        pytest.fail("Key in environment error")
    assert name in message and "32 bytes" in message


def test_private_responses_replace_all_cache_directives():
    expected = ("Cache-Control", "private, no-store")
    keep = ("Content-Type", "application/json")
    assert session.NO_STORE_HEADERS == (expected,)
    assert session.with_no_store([]) == [expected]
    headers = [("cache-control", "public"), keep, ("CACHE-Control", "max-age=60")]
    assert session.with_no_store(headers) == [keep, expected]


def test_open_workshop_uses_fresh_random_ids(monkeypatch):
    sizes = []
    generate = secrets.token_urlsafe

    def record(size):
        sizes.append(size)
        return generate(size)

    monkeypatch.setattr(secrets, "token_urlsafe", record)
    sessions = session.Sessions(secrets.token_bytes(32))
    first, _ = sessions.open_workshop()
    second, _ = sessions.open_workshop()
    assert first != second
    assert len(sizes) == 2 and min(sizes) >= 16


@pytest.mark.parametrize("kind", ["visitor", "owner", "takeback"])
def test_signed_fields(kind):
    key = secrets.token_bytes(32)
    sessions = session.Sessions(key, clock=lambda: 1.25)
    workshop, token = sessions.open_workshop()
    if kind == "owner":
        token = sessions.owner_token(workshop)
    elif kind == "takeback":
        token = sessions.takeback_token(workshop)
    raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
    payload, tag = raw[:-32], raw[-32:]
    fields = [kind, workshop, "1.25", "1801.25"]
    assert json.loads(payload) == fields
    data = bytearray()
    for field in ["say-uncheese/session/v1", *fields]:
        part = field.encode()
        data.extend(len(part).to_bytes(8, "big"))
        data.extend(part)
    if not hmac.compare_digest(tag, hmac.digest(key, data, hashlib.sha256)):
        pytest.fail("Wrong domain, field lengths or tag")


@pytest.mark.parametrize("padded", [True, False])
def test_env_key_accepts_matching_session(monkeypatch, padded):
    key = secrets.token_bytes(32)
    encoded = base64.urlsafe_b64encode(key).decode()
    monkeypatch.setenv("SAY_UNCHEESE_SESSION_KEY", encoded if padded else encoded.rstrip("="))
    workshop, token = session.Sessions(key).open_workshop()
    verdict = session.Sessions.from_env().check(f"Bearer {token}", workshop)
    assert isinstance(verdict, session.Verdict)
    assert (verdict.status, verdict.kind) == (200, "visitor")


def test_bad_headers():
    sessions = session.Sessions(secrets.token_bytes(32))
    workshop, token = sessions.open_workshop()
    headers = [
        None,
        "",
        token,
        f"Basic {token}",
        f"Bearer  {token}",
        f"Bearer {token}\n",
        "Bearer ",
        "Bearer garbage",
        "Bearer \ud800",
        "Bearer !!!",
    ]
    for header in headers:
        verdict = sessions.check(header, workshop)
        assert (verdict.status, verdict.kind) == (401, None)


def test_malformed_payloads():
    sessions = session.Sessions(secrets.token_bytes(32))
    for payload in [b"\xff", b"[]", b"null", b"[1,2,3,4]", b"[" * 2000, b'{"a":1}']:
        raw = payload + secrets.token_bytes(32)
        token = base64.urlsafe_b64encode(raw).decode().rstrip("=")
        verdict = sessions.check(f"Bearer {token}", "workshop")
        assert verdict.status == 401


def test_any_changed_byte_fails():
    sessions = session.Sessions(secrets.token_bytes(32), clock=lambda: 1.25)
    workshop, token = sessions.open_workshop()
    assert_status(sessions.check(f"Bearer {token}", workshop), 200)
    for i, char in enumerate(token):
        changed = token[:i] + chr(ord(char) ^ 1) + token[i + 1 :]
        verdict = sessions.check(f"Bearer {changed}", workshop)
        assert verdict.status == 401


def test_rejects_other_encodings_of_same_fields():
    sessions = session.Sessions(secrets.token_bytes(32))
    workshop, token = sessions.open_workshop()
    raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
    spaced = base64.urlsafe_b64encode(b" " + raw).decode().rstrip("=")
    for changed in [spaced, token + "="]:
        verdict = sessions.check(f"Bearer {changed}", workshop)
        assert verdict.status == 401


def test_different_keys():
    first = session.Sessions(secrets.token_bytes(32))
    second = session.Sessions(secrets.token_bytes(32))
    for source, target in [(first, second), (second, first)]:
        workshop, token = source.open_workshop()
        header = f"Bearer {token}"
        assert_status(source.check(header, workshop), 200)
        assert_status(target.check(header, workshop), 401)


@pytest.mark.parametrize(
    "need",
    [
        pytest.param("visitor", id="events"),
        pytest.param("visitor", id="receipt"),
        pytest.param("visitor", id="card-download"),
        pytest.param("takeback", id="take-back"),
        pytest.param("visitor", id="picture-upload"),
        pytest.param("visitor", id="grant"),
    ],
)
def test_workshop_operations(need):
    sessions = session.Sessions(secrets.token_bytes(32))
    first, token = sessions.open_workshop()
    second, _ = sessions.open_workshop()
    header = f"Bearer {token}"
    assert_status(sessions.check(header, first, need), 200)
    assert_status(sessions.check(header, second, need), 403)


def test_owner_access():
    sessions = session.Sessions(secrets.token_bytes(32))
    first, visitor = sessions.open_workshop()
    second, _ = sessions.open_workshop()
    owner = f"Bearer {sessions.owner_token(first)}"
    assert_status(sessions.check(f"Bearer {visitor}", first, need="owner"), 403)
    for need in ["visitor", "owner", "takeback"]:
        verdict = sessions.check(owner, first, need)
        assert (verdict.status, verdict.kind) == (200, "owner")
        assert_status(sessions.check(owner, second, need), 403)


def test_takeback_access_and_lifetime():
    now = 10.0
    sessions = session.Sessions(secrets.token_bytes(32), ttl=2.5, clock=lambda: now)
    first, _ = sessions.open_workshop()
    second, _ = sessions.open_workshop()
    header = f"Bearer {sessions.takeback_token(first)}"
    other = f"Bearer {sessions.takeback_token(second)}"
    for need in ("visitor", "owner", "unknown"):
        assert_status(sessions.check(header, first, need), 403)
    assert_status(sessions.check(header, first, "takeback"), 200)
    assert_status(sessions.check(header, second, "takeback"), 403)
    sessions.close(first)
    assert_status(sessions.check(header, first, "takeback"), 401)
    assert_status(sessions.check(other, second, "takeback"), 200)
    now += 2.5
    assert_status(sessions.check(other, second, "takeback"), 401)


def test_unknown_need_denied():
    sessions = session.Sessions(secrets.token_bytes(32))
    workshop, token = sessions.open_workshop()
    for value in [token, sessions.owner_token(workshop)]:
        verdict = sessions.check(f"Bearer {value}", workshop, need="unknown")
        assert verdict.status == 403


@given(st.text(min_size=1), st.text(min_size=1))
def test_distinct_workshops_never_share_access(first, second):
    assume(first != second)
    sessions = session.Sessions(secrets.token_bytes(32))
    with patch.object(secrets, "token_urlsafe", return_value=first):
        _, visitor = sessions.open_workshop()
    for token in [visitor, sessions.owner_token(first)]:
        header = f"Bearer {token}"
        assert_status(sessions.check(header, first), 200)
        assert_status(sessions.check(header, second), 403)


def test_expiration_boundary():
    now = 10.0
    sessions = session.Sessions(secrets.token_bytes(32), ttl=2.5, clock=lambda: now)
    workshop, visitor = sessions.open_workshop()
    owner = sessions.owner_token(workshop)
    for token in [visitor, owner]:
        header = f"Bearer {token}"
        now = 12.499
        assert_status(sessions.check(header, workshop), 200)
        now = 12.5
        assert_status(sessions.check(header, workshop), 401)
        now = 13.0
        assert_status(sessions.check(header, "elsewhere"), 401)


def test_close_ends_only_one_workshop():
    sessions = session.Sessions(secrets.token_bytes(32))
    first, visitor = sessions.open_workshop()
    owner = sessions.owner_token(first)
    second, other = sessions.open_workshop()
    sessions.close(first)
    for value in [visitor, owner, sessions.owner_token(first)]:
        header = f"Bearer {value}"
        assert_status(sessions.check(header, first), 401)
        assert_status(sessions.check(header, second), 401)
    for value in [other, sessions.owner_token(second)]:
        header = f"Bearer {value}"
        assert_status(sessions.check(header, second), 200)
        assert_status(sessions.check(header, first), 403)


def test_reasons_do_not_disclose_secrets():
    key = secrets.token_hex(16)
    sessions = session.Sessions(key.encode())
    workshop, visitor = sessions.open_workshop()
    header = f"Bearer {visitor}"
    verdicts = [
        sessions.check(header, workshop),
        sessions.check(header, "other"),
        sessions.check(header, workshop, need="owner"),
        sessions.check(header + "!", workshop),
    ]
    sessions.close(workshop)
    verdicts.append(sessions.check(header, workshop))
    for verdict in verdicts:
        if key in verdict.reason or visitor in verdict.reason:
            pytest.fail("Session secret in verdict")
    assert [v.status for v in verdicts] == [200, 403, 403, 401, 401]


def test_prune_closed_after_ttl():
    now = 0
    sessions = session.Sessions(secrets.token_bytes(32), ttl=10, clock=lambda: now)
    first, visitor = sessions.open_workshop()
    sessions.close(first)
    now = 9
    late = sessions.owner_token(first)
    second, other = sessions.open_workshop()
    sessions.close(second)
    assert_status(sessions.check(f"Bearer {visitor}", first), 401)
    assert len(sessions._closed) == 2
    now = 10
    assert_status(sessions.check(f"Bearer {other}", second), 401)
    assert len(sessions._closed) == 1
    assert_status(sessions.check(f"Bearer {late}", first), 401)
    now = 20
    sessions.close("next")
    assert len(sessions._closed) == 1
