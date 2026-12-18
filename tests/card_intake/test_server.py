"""Call the host intake directly, without a listening socket."""

import json
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from socketserver import ThreadingMixIn
from stat import S_IMODE
from threading import Barrier
from unittest.mock import patch

import pytest
from PIL import Image

from services.card_intake.server import IntakeApp
from services.renderer_py.render import approved_recipe, render

JOB = "job-123"
PATH = f"/intake/{JOB}"
HELPER = "Desk_2-a"
PICTURE = "/p/Blue_sky-1.png"


def request(app, method, path, status, body=b"", **headers):
    env = {
        "REQUEST_METHOD": method,
        "PATH_INFO": path,
        "wsgi.input": BytesIO(body),
        **{key: value for key, value in headers.items() if value is not None},
    }
    response = []

    def start_response(line, fields):
        response.append((int(line.split()[0]), dict(fields)))

    data = b"".join(app(env, start_response))
    [(code, fields)] = response
    assert code == status
    assert fields["Cache-Control"] == "no-store"
    assert int(fields["Content-Length"]) == len(data)
    if data:
        assert fields["Content-Type"] == "application/json"
        return json.loads(data)


@pytest.mark.parametrize("picture", [PICTURE, None])
def test_plan(tmp_path, picture):
    app = IntakeApp(tmp_path)
    app.register(JOB, HELPER, picture, ["globe-v1"])
    assert request(app, "GET", PATH + "/plan", 200) == {
        "job_id": JOB,
        "helper_id": HELPER,
        "picture_path": picture,
    }


@pytest.mark.parametrize(
    ("job", "helper", "picture", "recipes"),
    [
        ("ab", HELPER, None, ["foil-v1"]),
        ("-ab", HELPER, None, ["foil-v1"]),
        ("ABC", HELPER, None, ["foil-v1"]),
        ("a" * 64, HELPER, None, ["foil-v1"]),
        (JOB, "", None, ["foil-v1"]),
        (JOB, "a" * 65, None, ["foil-v1"]),
        (JOB, "a/b", None, ["foil-v1"]),
        (JOB, HELPER, "/p/../file", ["foil-v1"]),
        (JOB, HELPER, "/p/.file", ["foil-v1"]),
        (JOB, HELPER, "/p/" + "a" * 101, ["foil-v1"]),
        (JOB, HELPER, "/b/file", ["foil-v1"]),
        (JOB, HELPER, PICTURE, ["foil-v1", "other"]),
    ],
)
def test_invalid_registration(tmp_path, job, helper, picture, recipes):
    with pytest.raises(ValueError):
        IntakeApp(tmp_path).register(job, helper, picture, recipes)


def test_duplicate_job_cannot_replace_plan(tmp_path):
    app = IntakeApp(tmp_path)
    app.register(JOB, HELPER, PICTURE, ["post-v1"])
    with pytest.raises(ValueError):
        app.register(JOB, "other", None, ["foil-v1"])
    assert request(app, "GET", PATH + "/plan", 200)["helper_id"] == HELPER


def test_routes(tmp_path):
    app = IntakeApp(tmp_path)
    app.register(JOB, HELPER, None, ["foil-v1"])
    request(app, "POST", PATH + "/plan", 405)
    request(app, "GET", PATH, 405)
    request(app, "GET", "/intake/unknown/plan", 404)
    request(app, "POST", "/intake/unknown", 404)
    request(app, "POST", PATH + "/register", 404)


def test_serve_uses_threads(tmp_path):
    app = IntakeApp(tmp_path)
    with patch("services.card_intake.server.make_server") as factory:
        app.serve("localhost", 0)
    host, port, target, server, _handler = factory.call_args.args
    assert (host, port, target) == ("localhost", 0, app)
    assert issubclass(server, ThreadingMixIn)
    factory.return_value.__enter__.return_value.serve_forever.assert_called_once()


def picture(fmt="PNG"):
    buf = BytesIO()
    Image.new("RGB", (12, 8), (40, 80, 120)).save(buf, format=fmt)
    return buf.getvalue()


@pytest.fixture
def app(tmp_path):
    app = IntakeApp(tmp_path)
    app.register(JOB, HELPER, PICTURE, iter(["globe-v1", "envelope-v1", "tag-v1"]))
    return app


def post(app, body=b"", status=201, path=PATH, **changes):
    headers = {
        "HTTP_X_RECIPE_ID": "globe-v1",
        "HTTP_X_HELPER_ID": HELPER,
        "HTTP_X_PHOTO": "present" if body else "none",
        "CONTENT_TYPE": "application/octet-stream",
        "CONTENT_LENGTH": str(len(body)),
    }
    return request(app, "POST", path, status, body, **(headers | changes))


def check_error(data, field):
    assert set(data) == {"error", "field", "fix"}
    assert data["field"] == field
    assert data["error"].strip()
    assert data["fix"].strip()


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"path": "/intake/Bad"}, "job_id"),
        ({"path": "/intake/ab"}, "job_id"),
        ({"HTTP_X_HELPER_ID": None}, "X-Helper-Id"),
        ({"HTTP_X_HELPER_ID": "a b"}, "X-Helper-Id"),
        ({"HTTP_X_RECIPE_ID": None}, "X-Recipe-Id"),
        ({"HTTP_X_RECIPE_ID": "../file"}, "X-Recipe-Id"),
        ({"HTTP_X_RECIPE_ID": "post-v1"}, "X-Recipe-Id"),
        ({"HTTP_X_RECIPE_ID": "envelope-v1"}, "X-Photo"),
        ({"HTTP_X_RECIPE_ID": "tag-v1"}, "X-Photo"),
        ({"HTTP_X_PHOTO": None}, "X-Photo"),
        ({"HTTP_X_PHOTO": "yes"}, "X-Photo"),
        ({"HTTP_X_PHOTO": "none"}, "Content-Length"),
        ({"CONTENT_TYPE": None}, "Content-Type"),
        ({"CONTENT_TYPE": "image/png"}, "Content-Type"),
        ({"CONTENT_LENGTH": None}, "Content-Length"),
        ({"CONTENT_LENGTH": ""}, "Content-Length"),
        ({"CONTENT_LENGTH": "-1"}, "Content-Length"),
        ({"CONTENT_LENGTH": "1.5"}, "Content-Length"),
        ({"CONTENT_LENGTH": "0"}, "Content-Length"),
        ({"CONTENT_LENGTH": "1"}, "Content-Length"),
        ({"CONTENT_LENGTH": "999"}, "Content-Length"),
    ],
)
def test_invalid_post(app, changes, field):
    check_error(post(app, picture(), 400, **changes), field)


def test_bad_body(app, tmp_path):
    check_error(post(app, b"not a picture", 400), "body")
    check_error(post(app, picture("GIF"), 400), "body")
    check_error(post(app, status=400, HTTP_X_PHOTO="present"), "Content-Length")
    check_error(post(app, b"extra", 400, HTTP_X_PHOTO="none", CONTENT_LENGTH="0"), "Content-Length")
    assert not list(tmp_path.rglob("*"))


def test_no_planned_picture(tmp_path):
    app = IntakeApp(tmp_path)
    app.register(JOB, HELPER, None, ["globe-v1"])
    check_error(post(app, picture(), 400), "X-Photo")


def test_other_helper(app):
    check_error(post(app, status=403, HTTP_X_HELPER_ID="other"), "X-Helper-Id")


def test_body_limit(tmp_path):
    photo = picture()
    app = IntakeApp(tmp_path, max_bytes=len(photo) - 1)
    app.register(JOB, HELPER, PICTURE, ["globe-v1"])
    post(app, photo, 413)


@pytest.mark.parametrize("fmt", ["PNG", "JPEG"])
def test_photo_card(app, tmp_path, fmt):
    photo = picture(fmt)
    result = post(app, photo)
    folder = tmp_path / "jobs" / JOB / "1"
    card = folder / "card.png"
    digest = sha256(photo).hexdigest()
    assert result == {
        "job_id": JOB,
        "recipe_id": "globe-v1",
        "version": 1,
        "card_sha256": sha256(card.read_bytes()).hexdigest(),
        "photo_sha256": digest,
    }
    manifest = json.loads((folder / "manifest.json").read_bytes())
    assert manifest["recipe"]["assets"] == {"photo": digest}
    assert manifest["png_sha256"] == result["card_sha256"]
    [record] = app.cards(JOB)
    assert Path(record["path"]) == card
    assert {"job_id": JOB, **{k: v for k, v in record.items() if k != "path"}} == result
    files = set()
    for entry in tmp_path.rglob("*"):
        if entry.is_dir():
            assert S_IMODE(entry.stat().st_mode) == 0o700
        else:
            files.add(entry)
            assert S_IMODE(entry.stat().st_mode) == 0o600
            assert photo not in entry.read_bytes()
    assert files == {card, folder / "manifest.json"}


def test_clean_card(tmp_path):
    app = IntakeApp(tmp_path)
    app.register(JOB, HELPER, None, ["globe-v1"])
    result = post(app)
    expected = render(approved_recipe("globe-v1"))
    assert result["photo_sha256"] is None
    assert result["card_sha256"] == sha256(expected).hexdigest()
    [record] = app.cards(JOB)
    assert Path(record["path"]).read_bytes() == expected
    assert record["photo_sha256"] is None


def test_concurrent_versions(app):
    ready = Barrier(2)

    def submit(recipe):
        ready.wait(timeout=5)
        return post(app, HTTP_X_RECIPE_ID=recipe)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, ["envelope-v1", "tag-v1"]))
    cards = app.cards(JOB)
    assert [card["version"] for card in cards] == [1, 2]
    assert sorted(result["version"] for result in results) == [1, 2]
    for result in results:
        card = cards[result["version"] - 1]
        assert card["recipe_id"] == result["recipe_id"]
        assert sha256(Path(card["path"]).read_bytes()).hexdigest() == result["card_sha256"]


def test_interrupted_upload(app):
    class Interrupted:
        def read(self, size):
            raise ConnectionResetError

    result = post(app, picture(), 400, **{"wsgi.input": Interrupted()})
    check_error(result, "Content-Length")
    assert app.cards(JOB) == []


def test_failed_publish_leaves_no_version(app, tmp_path):
    with patch.object(Path, "rename", side_effect=OSError("write failed")):
        post(app, picture(), 500)
    assert not list((tmp_path / "jobs" / JOB).iterdir())
    assert app.cards(JOB) == []
    assert post(app)["version"] == 1
