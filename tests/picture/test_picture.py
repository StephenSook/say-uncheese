import secrets

import pytest

from services.picture.server import PictureApp
from tests.picture.wsgi import counters, paused_download, request


def test_health_and_no_uploads(tmp_path):
    app = PictureApp(tmp_path)
    assert b"".join(request(app, "/health"))
    request(app, "/p/card", 405, method="POST")
    request(app, "/unknown", 404)
    request(app, "/p/card", 404, helper="elf")


def test_capped_put_and_download(tmp_path):
    app = PictureApp(tmp_path, max_bytes=4)
    with pytest.raises(ValueError, match="max_bytes"):
        app.put("large", b"abcde")
    request(app, "/p/large", 404, helper="elf")
    app.put("card", b"abcd")
    assert b"".join(request(app, "/p/card", helper="elf-1")) == b"abcd"


@pytest.fixture
def admin(monkeypatch):
    value = secrets.token_hex()
    monkeypatch.setenv("PICTURE_ADMIN_TOKEN", value)
    return value


@pytest.mark.parametrize("helper", [None, "", "two words", "a/b", "x" * 65, "a\n", "é"])
def test_helper_error_gives_the_fix(tmp_path, helper):
    app = PictureApp(tmp_path)
    app.put("card", b"abcdef")
    message = b"".join(request(app, "/p/card", 400, helper=helper))
    assert b"X-Helper-Id" in message
    assert b"1-64" in message and b"letters" in message


@pytest.mark.parametrize("asset", ["", "..", "../card", "a/b", "x" * 101])
def test_invalid_asset_id(tmp_path, asset):
    app = PictureApp(tmp_path)
    with pytest.raises(ValueError, match="asset_id"):
        app.put(asset, b"abc")
    request(app, "/p/" + asset, 404, helper="elf")


@pytest.mark.parametrize(
    ("action", "method"), [("counters", "GET"), ("takeback", "POST"), ("purge", "POST")]
)
def test_admin_required_and_private(tmp_path, admin, action, method, monkeypatch, capsys):
    app = PictureApp(tmp_path)
    app.put("card", b"abcdef")
    path = "/admin/card/" + action
    for credential in [None, secrets.token_hex(), "é"]:
        denied = request(app, path, 401, method=method, auth=credential)
        assert not b"".join(denied)
    monkeypatch.delenv("PICTURE_ADMIN_TOKEN")
    request(app, path, 401, method=method, auth=admin)
    monkeypatch.setenv("PICTURE_ADMIN_TOKEN", "")
    request(app, path, 401, method=method, auth="")
    monkeypatch.setenv("PICTURE_ADMIN_TOKEN", admin)
    assert b"".join(request(app, "/p/card", helper="elf")) == b"abcdef"
    body = request(app, path, 200, method=method, auth=admin)
    output = capsys.readouterr()
    leaked = admin in output.out + output.err or admin.encode() in b"".join(body)
    assert not leaked


def test_counts_by_asset_and_helper(tmp_path, admin):
    app = PictureApp(tmp_path)
    app.put("card", b"abc")
    app.put("second", b"de")
    for helper in ("a", "b", "a"):
        assert b"".join(request(app, "/p/card", helper=helper)) == b"abc"
    assert b"".join(request(app, "/p/second", helper="a")) == b"de"
    assert counters(app, admin)["helpers"] == {
        "a": {"requests": 2, "bytes_sent": 6, "completed": 2, "closed_first": "none"},
        "b": {"requests": 1, "bytes_sent": 3, "completed": 1, "closed_first": "none"},
    }
    assert counters(app, admin, "second")["helpers"] == {
        "a": {"requests": 1, "bytes_sent": 2, "completed": 1, "closed_first": "none"}
    }


def test_takeback_during_paced_download(tmp_path, admin, monkeypatch):
    delays = []
    monkeypatch.setattr("time.sleep", delays.append)
    app = PictureApp(tmp_path, chunk_size=2, delay=0.25)
    app.put("card", b"abcde")
    stream = paused_download(app, "/p/card", helper="elf")
    assert next(stream) == b"ab"
    assert delays == [0.25]
    report = counters(app, admin)
    assert report["chunk_size"] == 2 and report["delay"] == 0.25
    assert report["helpers"]["elf"]["bytes_sent"] == 2
    assert report["helpers"]["elf"]["completed"] == 0
    request(app, "/admin/card/takeback", method="POST", auth=admin)
    for origin in (app, PictureApp(tmp_path)):
        assert b"".join(request(origin, "/p/card", 410, helper="elf")) == b""
    assert list(stream) == [b"cd", b"e"]
    assert delays == [0.25, 0.25]
    stream.close()
    row = counters(app, admin)["helpers"]["elf"]
    assert row["closed_first"] != "server"
    assert row == {"requests": 1, "bytes_sent": 5, "completed": 1, "closed_first": "none"}


@pytest.mark.parametrize("chunks", [0, 1, 2])
def test_close_at_chunk_boundary(tmp_path, admin, chunks):
    app = PictureApp(tmp_path, chunk_size=2)
    app.put("card", b"abcd")
    written = []

    def write(chunk):
        if len(written) == chunks:
            raise BrokenPipeError
        written.append(chunk)

    if chunks < 2:
        with pytest.raises(BrokenPipeError):
            request(app, "/p/card", helper="elf", write=write)
    else:
        request(app, "/p/card", helper="elf", write=write)
    assert written == [b"ab", b"cd"][:chunks]
    assert counters(app, admin)["helpers"]["elf"] == {
        "requests": 1,
        "bytes_sent": chunks * 2,
        "completed": int(chunks == 2),
        "closed_first": "client" if chunks < 2 else "none",
    }


def test_purge_alone_deletes_bytes_and_keeps_counters(tmp_path, admin):
    app = PictureApp(tmp_path)
    app.put("card", b"abc")
    [stored] = list(app.directory.iterdir())
    assert b"".join(request(app, "/p/card", helper="elf")) == b"abc"
    before = counters(app, admin)
    request(app, "/admin/card/takeback", method="POST", auth=admin)
    assert stored.read_bytes() == b"abc"
    request(app, "/admin/card/purge", method="POST", auth=admin)
    assert not stored.exists()
    assert counters(app, admin) == before
    request(app, "/p/card", 410, helper="elf")
    with pytest.raises(FileExistsError):
        app.put("card", b"new")


def test_wrong_admin_method_has_no_effect(tmp_path, admin):
    app = PictureApp(tmp_path)
    app.put("card", b"abc")
    for action in ("purge", "takeback"):
        request(app, "/admin/card/" + action, 405, auth=admin)
    assert b"".join(request(app, "/p/card", helper="elf")) == b"abc"


def test_failed_final_write_does_not_count(tmp_path, admin):
    app = PictureApp(tmp_path, chunk_size=2)
    app.put("card", b"abc")
    written = []

    def write(chunk):
        if written:
            raise BrokenPipeError
        written.append(chunk)

    env = {"REQUEST_METHOD": "GET", "PATH_INFO": "/p/card", "HTTP_X_HELPER_ID": "elf"}
    with pytest.raises(BrokenPipeError):
        app(env, lambda status, headers: write)
    assert written == [b"ab"]
    assert counters(app, admin)["helpers"]["elf"] == {
        "requests": 1,
        "bytes_sent": 2,
        "completed": 0,
        "closed_first": "client",
    }


@pytest.mark.parametrize("options", [{"chunk_size": 0}, {"delay": -1}, {"delay": float("nan")}])
def test_invalid_pace(tmp_path, options):
    with pytest.raises(ValueError):
        PictureApp(tmp_path, **options)


def test_empty_body_completes_once(tmp_path, admin):
    app = PictureApp(tmp_path)
    app.put("card", b"")
    assert request(app, "/p/card", helper="elf") == []
    assert counters(app, admin)["helpers"]["elf"] == {
        "requests": 1,
        "bytes_sent": 0,
        "completed": 1,
        "closed_first": "none",
    }


def test_admin_credential_cannot_be_recorded_as_helper(tmp_path, admin):
    app = PictureApp(tmp_path)
    app.put("card", b"abc")
    request(app, "/p/card", 400, helper=admin)
    assert counters(app, admin)["helpers"] == {}


def test_local_write_error_is_not_a_client_cut(tmp_path, admin):
    app = PictureApp(tmp_path)
    app.put("card", b"abc")

    def fail(chunk):
        raise RuntimeError("local writer failed")

    env = {"REQUEST_METHOD": "GET", "PATH_INFO": "/p/card", "HTTP_X_HELPER_ID": "elf"}
    with pytest.raises(RuntimeError, match="local writer failed"):
        app(env, lambda status, headers: fail)
    assert counters(app, admin)["helpers"]["elf"]["closed_first"] == "server"


def test_only_count_returned_writes(tmp_path, admin):
    app = PictureApp(tmp_path, chunk_size=2)
    app.put("card", b"abc")
    written = []

    def write(chunk):
        row = counters(app, admin)["helpers"]["elf"]
        assert row["bytes_sent"] == len(b"".join(written))
        assert row["completed"] == 0
        written.append(chunk)

    env = {"REQUEST_METHOD": "GET", "PATH_INFO": "/p/card", "HTTP_X_HELPER_ID": "elf"}
    body = app(env, lambda status, headers: write)
    assert written == [b"ab", b"c"]
    assert list(body) == []
    assert counters(app, admin)["helpers"]["elf"]["completed"] == 1


@pytest.mark.parametrize(
    ("first", "later", "reason"),
    [
        (BrokenPipeError, None, "client"),
        (BrokenPipeError, RuntimeError, "client"),
        (RuntimeError, BrokenPipeError, "server"),
    ],
)
def test_first_close_survives_retry(tmp_path, admin, first, later, reason):
    app = PictureApp(tmp_path, chunk_size=2)
    app.put("card", b"abc")

    def attempt(error):
        def write(chunk):
            if chunk == b"c":
                raise error

        with pytest.raises(error):
            request(app, "/p/card", helper="elf", write=write)

    attempt(first)
    if later is None:
        assert b"".join(request(app, "/p/card", helper="elf")) == b"abc"
    else:
        attempt(later)
    assert counters(app, admin)["helpers"]["elf"] == {
        "requests": 2,
        "bytes_sent": 5 if later is None else 4,
        "completed": int(later is None),
        "closed_first": reason,
    }
