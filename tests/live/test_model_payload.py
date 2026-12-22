"""Check the worker's configured route without starting a gateway or workshop."""

import json
import os
from base64 import b64encode
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image

from services.worker import __main__ as worker
from services.workshop.live import LiveSettings, model_proxy


def live_settings():
    if not __debug__ or os.environ.get("SAY_UNCHEESE_LIVE") != "1":
        raise RuntimeError("Run with assertions and SAY_UNCHEESE_LIVE=1.")
    worker.load_credentials()
    return LiveSettings.from_env()


def _chat_reply(response):
    # Keep even a malformed host response out of assertion diagnostics.
    try:
        reply = json.loads(b"".join(response))
        return isinstance(reply["choices"][0]["message"], dict)
    except (ValueError, KeyError, IndexError, TypeError):
        return False


def exercise(settings, folder: Path):
    picture = BytesIO()
    Image.new("RGB", (8, 8), "green").save(picture, "PNG")
    digest = sha256(picture.getvalue()).hexdigest()
    record = folder / "model-requests.jsonl"
    record.touch(mode=0o600, exist_ok=False)
    proxy = model_proxy(settings, record, lambda: {digest})
    connect = proxy.connect
    calls = 0

    def counted(*args, **kwargs):
        nonlocal calls
        calls += 1
        if rule != "pass":
            raise AssertionError("A negative control reached the upstream connection.")
        return connect(*args, **kwargs)

    proxy.connect = counted
    cases = {
        "pass": "Say hello.",
        "image": [{"type": "image_url", "image_url": {"url": "https://example.invalid/x.png"}}],
        "base64": b64encode(b"test" * 64).decode(),
        "hex": "ab" * 128,
        "picture_digest": digest,
    }
    report = []
    for rule, content in cases.items():
        body = json.dumps(
            {
                "model": settings.model_route.model,
                "messages": [{"role": "user", "content": content}],
                "stream": False,
                "max_tokens": 16,
            }
        ).encode()
        request = {
            "REQUEST_METHOD": "POST",
            "PATH_INFO": "/chat/completions",
            "CONTENT_TYPE": "application/json",
            "CONTENT_LENGTH": str(len(body)),
            "wsgi.input": BytesIO(body),
        }
        before = calls
        statuses = []
        response = proxy(request, lambda line, headers, out=statuses: out.append(int(line[:3])))
        if rule == "pass":
            valid = _chat_reply(response)
            assert statuses == [200] and valid and calls > before
        else:
            assert statuses == [400] and calls == before
            assert json.loads(b"".join(response))["rule"] == rule
        rows = list(map(json.loads, record.read_text().splitlines()))
        assert len(rows) == len(report) + 1
        row = rows[-1]
        assert row["method"] == "POST" and row["path"] == "/chat/completions"
        assert row["build_id"] == settings.build_id and row["verdict"] == rule
        assert row["body_sha256"] == sha256(body).hexdigest()
        assert len(row["tries"]) == calls - before
        if rule == "pass":
            assert row["tries"][-1]["status"] == 200
        report.append(row | {"upstream_calls": calls - before})
    assert digest not in record.read_text()
    return report


if __name__ == "__main__":
    # The installed worker has no pytest dependency. Run the same assertions.
    try:
        with TemporaryDirectory() as temp:
            report = exercise(live_settings(), Path(temp))
        print(json.dumps(report))
    except Exception:
        raise SystemExit("Model payload check failed.") from None
else:
    import pytest

    pytestmark = pytest.mark.live

    def test_model_payload(tmp_path, pytestconfig):
        if os.environ.get("SAY_UNCHEESE_LIVE") != "1":
            if pytestconfig.getoption("markexpr"):
                pytest.fail("Set SAY_UNCHEESE_LIVE=1 on the configured worker.")
            pytest.skip("Needs a live workshop worker.")
        exercise(live_settings(), tmp_path)
