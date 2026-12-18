"""In-process calls shared by the origin tests."""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event

ASSET = "fixture-asset-00000001"
SECOND = "fixture-asset-00000002"


def request(app, path, status=200, *, method="GET", helper=None, auth=None, write=None):
    env = {"REQUEST_METHOD": method, "PATH_INFO": path}
    if helper is not None:
        env["HTTP_X_HELPER_ID"] = helper
    if auth is not None:
        env["HTTP_AUTHORIZATION"] = f"Bearer {auth}"
    response = []
    chunks = []

    def start_response(line, headers):
        response.append((int(line.split()[0]), dict(headers)))
        return chunks.append if write is None else write

    body = list(app(env, start_response))
    [(code, headers)] = response
    assert code == status
    assert headers["Cache-Control"] == "private, no-store"
    if headers["Content-Type"] == "application/octet-stream":
        assert body == []
    return chunks + body


def paused_download(app, path, helper):
    """Hold the second write open while the test withdraws the picture."""
    paused = Event()
    resume = Event()
    chunks = []

    def write(chunk):
        if len(chunks) == 1:
            paused.set()
            assert resume.wait(timeout=5)
        chunks.append(chunk)

    with ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(request, app, path, helper=helper, write=write)
        try:
            assert paused.wait(timeout=5)
            yield chunks[0]
        finally:
            resume.set()
        result.result()
        yield from chunks[1:]


def counters(app, admin, asset=ASSET):
    return json.loads(b"".join(request(app, f"/admin/{asset}/counters", auth=admin)))
