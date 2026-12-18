"""In-process calls shared by the origin tests."""

import json


def request(app, path, status=200, *, method="GET", helper=None, auth=None):
    env = {"REQUEST_METHOD": method, "PATH_INFO": path}
    if helper is not None:
        env["HTTP_X_HELPER_ID"] = helper
    if auth is not None:
        env["HTTP_AUTHORIZATION"] = f"Bearer {auth}"
    response = []

    def start_response(line, headers):
        response.append((int(line.split()[0]), dict(headers)))

    body = app(env, start_response)
    [(code, headers)] = response
    assert code == status
    assert headers["Cache-Control"] == "private, no-store"
    return body


def counters(app, admin, asset="card"):
    return json.loads(b"".join(request(app, f"/admin/{asset}/counters", auth=admin)))
