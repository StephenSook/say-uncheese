import os
import re
import secrets
import socket
import time
from threading import Thread
from unittest.mock import ANY, Mock
from wsgiref.simple_server import make_server

import pytest

from services.picture.server import PictureApp, _Download, _QuietHandler, _ThreadedServer
from tests.picture.wsgi import ASSET, SECOND, counters, paused_download, request


def test_health_and_no_uploads(tmp_path):
    app = PictureApp(tmp_path)
    assert b"".join(request(app, "/health"))
    request(app, f"/p/{ASSET}", 405, method="POST")
    request(app, "/unknown", 404)
    request(app, f"/p/{ASSET}", 404, helper="elf")


def test_capped_put_and_download(tmp_path):
    app = PictureApp(tmp_path, max_bytes=4)
    with pytest.raises(ValueError, match="max_bytes"):
        app.put(ASSET, b"abcde")
    request(app, f"/p/{ASSET}", 404, helper="elf")
    app.put(ASSET, b"abcd")
    assert b"".join(request(app, f"/p/{ASSET}", helper="elf-1")) == b"abcd"


@pytest.fixture
def admin(monkeypatch):
    value = secrets.token_hex()
    monkeypatch.setenv("PICTURE_ADMIN_TOKEN", value)
    return value


@pytest.mark.parametrize("helper", [None, "", "two words", "a/b", "x" * 65, "a\n", "é"])
def test_helper_error_gives_the_fix(tmp_path, helper):
    app = PictureApp(tmp_path)
    app.put(ASSET, b"abcdef")
    message = b"".join(request(app, f"/p/{ASSET}", 400, helper=helper))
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
    app.put(ASSET, b"abcdef")
    path = f"/admin/{ASSET}/" + action
    for credential in [None, secrets.token_hex(), "é"]:
        denied = request(app, path, 401, method=method, auth=credential)
        assert not b"".join(denied)
    monkeypatch.delenv("PICTURE_ADMIN_TOKEN")
    request(app, path, 401, method=method, auth=admin)
    monkeypatch.setenv("PICTURE_ADMIN_TOKEN", "")
    request(app, path, 401, method=method, auth="")
    monkeypatch.setenv("PICTURE_ADMIN_TOKEN", admin)
    assert b"".join(request(app, f"/p/{ASSET}", helper="elf")) == b"abcdef"
    body = request(app, path, 200, method=method, auth=admin)
    output = capsys.readouterr()
    leaked = admin in output.out + output.err or admin.encode() in b"".join(body)
    assert not leaked


def completed(requests, size):
    return {
        "requests": requests,
        "bytes_sent": size,
        "completed": requests,
        "closed_client": 0,
        "closed_server": 0,
        "closed_first": "none",
        "closed_ms": 0,
    }


def test_counts_by_asset_and_helper(tmp_path, admin):
    app = PictureApp(tmp_path)
    app.put(ASSET, b"abc")
    app.put(SECOND, b"de")
    for helper in ("a", "b", "a"):
        assert b"".join(request(app, f"/p/{ASSET}", helper=helper)) == b"abc"
    assert b"".join(request(app, f"/p/{SECOND}", helper="a")) == b"de"
    assert counters(app, admin)["helpers"] == {
        "a": completed(2, 6),
        "b": completed(1, 3),
    }
    assert counters(app, admin, SECOND)["helpers"] == {"a": completed(1, 2)}


def test_fold_helpers_per_asset(tmp_path, admin):
    app = PictureApp(tmp_path)
    app.put(ASSET, b"abc")
    app.put(SECOND, b"de")
    first = [f"h{i}" for i in range(64)]
    for helper in [*first, "extra", "extra", "another", "h0"]:
        request(app, f"/p/{ASSET}", helper=helper)
    report = counters(app, admin)
    assert set(report["helpers"]) == {*first, "other"}
    assert report["helpers"]["h0"]["requests"] == 2
    assert report["helpers"]["other"] == completed(3, 9)
    assert report["folded_ids"] == 2
    request(app, f"/p/{SECOND}", helper="extra")
    second = counters(app, admin, SECOND)
    assert set(second["helpers"]) == {"extra"}
    assert second["folded_ids"] == 0


def test_the_origin_keeps_the_counts_from_the_first_take_back(tmp_path, admin):
    app = PictureApp(tmp_path, chunk_size=1)
    app.put(ASSET, b"ab")
    assert counters(app, admin)["at_takeback"] is None
    stream = paused_download(app, f"/p/{ASSET}", helper="helper-a")
    assert next(stream) == b"a"
    request(app, f"/admin/{ASSET}/takeback", method="POST", auth=admin)
    closed = counters(app, admin)["at_takeback"]
    assert closed["helpers"]["helper-a"]["completed"] == 0
    assert closed["helpers"]["helper-a"]["requests"] == 1 and closed["folded_ids"] == 0
    assert list(stream) == [b"b"]
    # A repeated take-back keeps the first answer, so a retry cannot hide the late finish.
    request(app, f"/admin/{ASSET}/takeback", method="POST", auth=admin)
    report = counters(app, admin)
    assert report["helpers"]["helper-a"] == completed(1, 2)
    assert report["at_takeback"] == closed


def test_a_failed_disk_sync_does_not_move_the_counts_of_the_take_back(tmp_path, admin, monkeypatch):
    app = PictureApp(tmp_path, chunk_size=1)
    app.put(ASSET, b"ab")
    stream = paused_download(app, f"/p/{ASSET}", helper="helper-a")
    assert next(stream) == b"a"
    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", Mock(side_effect=OSError))
        with pytest.raises(OSError):
            request(app, f"/admin/{ASSET}/takeback", method="POST", auth=admin)
    # The marker already refuses new requests, so this is the moment that counts.
    request(app, f"/p/{ASSET}", 410, helper="helper-b")
    assert list(stream) == [b"b"]
    request(app, f"/admin/{ASSET}/takeback", method="POST", auth=admin)
    assert counters(app, admin)["at_takeback"]["helpers"]["helper-a"]["completed"] == 0


def test_a_count_that_fails_leaves_the_origin_open_for_a_retry(tmp_path, admin, monkeypatch):
    app = PictureApp(tmp_path)
    app.put(ASSET, b"ab")
    with monkeypatch.context() as patch:
        patch.setattr(type(app.counts[ASSET]), "report", Mock(side_effect=MemoryError))
        with pytest.raises(MemoryError):
            request(app, f"/admin/{ASSET}/takeback", method="POST", auth=admin)
    # A closed origin without its counts could never confirm what was open.
    request(app, f"/p/{ASSET}", helper="helper-a")
    request(app, f"/admin/{ASSET}/takeback", method="POST", auth=admin)
    assert counters(app, admin)["at_takeback"]["helpers"]["helper-a"]["completed"] == 1


def test_the_origin_records_when_a_download_broke(tmp_path, admin, monkeypatch):
    monkeypatch.setattr("services.picture.server.time.time_ns", lambda: 1_797_714_002_970_999_999)
    app = PictureApp(tmp_path, chunk_size=1)
    app.put(ASSET, b"ab")
    request(app, f"/p/{ASSET}", helper="helper-a")
    assert counters(app, admin)["helpers"]["helper-a"]["closed_ms"] == 0

    def write(chunk):
        raise BrokenPipeError

    with pytest.raises(BrokenPipeError):
        request(app, f"/p/{ASSET}", helper="helper-a", write=write)
    assert counters(app, admin)["helpers"]["helper-a"]["closed_ms"] == 1_797_714_002_970


class FullOnce(dict):
    full = True

    def __setitem__(self, key, value):
        if self.full:
            self.full = False
            raise MemoryError
        super().__setitem__(key, value)


def test_counts_that_cannot_be_kept_leave_the_origin_open(tmp_path, admin):
    app = PictureApp(tmp_path)
    app.put(ASSET, b"ab")
    app.closed = FullOnce()
    with pytest.raises(MemoryError):
        request(app, f"/admin/{ASSET}/takeback", method="POST", auth=admin)
    request(app, f"/p/{ASSET}", helper="helper-a")


def test_a_marker_that_cannot_be_made_keeps_no_counts(tmp_path, admin, monkeypatch):
    app = PictureApp(tmp_path)
    app.put(ASSET, b"ab")
    with monkeypatch.context() as patch:
        patch.setattr(type(tmp_path), "open", Mock(side_effect=OSError))
        with pytest.raises(OSError):
            request(app, f"/admin/{ASSET}/takeback", method="POST", auth=admin)
    request(app, f"/p/{ASSET}", helper="helper-a")
    request(app, f"/admin/{ASSET}/takeback", method="POST", auth=admin)
    assert counters(app, admin)["at_takeback"]["helpers"]["helper-a"]["completed"] == 1


def test_waiting_for_the_lock_does_not_move_the_end_of_a_download(tmp_path, admin, monkeypatch):
    clock = {"ms": 1_797_714_002_000}
    monkeypatch.setattr("services.picture.server.time.time_ns", lambda: clock["ms"] * 1_000_000)
    app = PictureApp(tmp_path)
    app.put(ASSET, b"ab")

    class SlowLock:
        def __enter__(self):
            clock["ms"] += 50

        def __exit__(self, *_):
            pass

    app.lock = SlowLock()

    def write(chunk):
        clock["ms"] = 1_797_714_002_970
        raise BrokenPipeError

    with pytest.raises(BrokenPipeError):
        request(app, f"/p/{ASSET}", helper="helper-a", write=write)
    assert counters(app, admin)["helpers"]["helper-a"]["closed_ms"] == 1_797_714_002_970


def test_each_run_of_the_origin_has_its_own_name(tmp_path, admin):
    app = PictureApp(tmp_path)
    app.put(ASSET, b"abc")
    request(app, f"/p/{ASSET}", helper="helper-a")
    before = counters(app, admin)
    assert re.fullmatch(r"[0-9a-f]{32}", before["run"])
    assert counters(app, admin)["run"] == before["run"]
    after = counters(PictureApp(tmp_path), admin)  # A restart forgets every count.
    assert after["helpers"] == {} and after["run"] != before["run"]


def test_large_overflow_stays_bounded(tmp_path, admin):
    app = PictureApp(tmp_path)
    app.put(ASSET, b"a")
    for i in range(2100):
        request(app, f"/p/{ASSET}", helper=str(i))
    report = counters(app, admin)
    assert len(report["helpers"]) == 65
    assert report["helpers"]["other"]["requests"] == 2100 - 64
    assert report["folded_ids_estimated"]
    assert 1024 < report["folded_ids"] <= 2100 - 64


@pytest.mark.parametrize("asset", ["short", "a" * 21, "a" * 22 + ".jpg"])
def test_refuse_weak_put(tmp_path, asset):
    with pytest.raises(ValueError, match="asset_id"):
        PictureApp(tmp_path).put(asset, b"abc")


def test_literal_other_is_separate(tmp_path, admin):
    app = PictureApp(tmp_path)
    app.put(ASSET, b"a")
    for helper in ["other", *(str(i) for i in range(64)), "other"]:
        request(app, f"/p/{ASSET}", helper=helper)
    report = counters(app, admin)
    assert report["helpers"]["id:other"]["requests"] == 2
    assert report["helpers"]["other"]["requests"] == report["folded_ids"] == 1


def test_takeback_during_paced_download(tmp_path, admin, monkeypatch):
    delays = []
    monkeypatch.setattr("time.sleep", delays.append)
    app = PictureApp(tmp_path, chunk_size=2, delay=0.25)
    app.put(ASSET, b"abcde")
    stream = paused_download(app, f"/p/{ASSET}", helper="elf")
    assert next(stream) == b"ab"
    assert delays == [0.25]
    report = counters(app, admin)
    assert report["chunk_size"] == 2 and report["delay"] == 0.25
    assert report["helpers"]["elf"]["bytes_sent"] == 2
    assert report["helpers"]["elf"]["completed"] == 0
    request(app, f"/admin/{ASSET}/takeback", method="POST", auth=admin)
    for origin in (app, PictureApp(tmp_path)):
        assert b"".join(request(origin, f"/p/{ASSET}", 410, helper="elf")) == b""
    assert list(stream) == [b"cd", b"e"]
    assert delays == [0.25, 0.25]
    stream.close()
    row = counters(app, admin)["helpers"]["elf"]
    assert row["closed_first"] != "server"
    assert row == completed(1, 5)


@pytest.fixture
def clock(monkeypatch):
    """A clock that only the pauses move."""
    now = [100.0]
    monkeypatch.setattr("time.monotonic", lambda: now[0])
    monkeypatch.setattr("time.sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))
    return now


@pytest.mark.parametrize("taken_back_at", [0, 2])
def test_takeback_holds_an_open_download_for_a_bounded_time(tmp_path, admin, clock, taken_back_at):
    app = PictureApp(tmp_path, chunk_size=10, hold_seconds=3)
    app.put(ASSET, bytes(60))
    app.put(SECOND, bytes(60))
    got = []

    def write(chunk):
        got.append((clock[0], len(chunk)))
        if len(got) == taken_back_at:
            request(app, f"/admin/{ASSET}/takeback", method="POST", auth=admin)

    if taken_back_at == 0:
        # Admitted, but nothing sent yet when the picture is taken back.
        stream = _Download(app, ASSET, bytes(60), app.counts[ASSET].row("elf"))
        request(app, f"/admin/{ASSET}/takeback", method="POST", auth=admin)
        stream.send(lambda status, headers: write)
    else:
        request(app, f"/p/{ASSET}", helper="elf", write=write)
    before, after = got[:taken_back_at], got[taken_back_at:]
    assert before == [(100.0, 10)] * taken_back_at
    held, rest = after[:6], after[6:]
    assert [size for _, size in held] == [1] * 6
    assert [at for at, _ in held] == [100.5, 101.0, 101.5, 102.0, 102.5, 103.0]
    # Nothing but OpenShell ends the download: without a new policy it still finishes.
    assert sum(size for _, size in got) == 60 and rest and rest[0][1] == 10
    assert counters(app, admin)["helpers"]["elf"]["completed"] == 1
    # Another picture keeps its pace.
    clock[0] = 100.0
    assert [len(c) for c in request(app, f"/p/{SECOND}", helper="elf")] == [10] * 6


@pytest.mark.parametrize("left", [1, 2, 3])
@pytest.mark.parametrize("delay", [0.0, 0.5])
def test_the_last_byte_waits_for_the_end_of_the_hold(tmp_path, admin, clock, left, delay):
    app = PictureApp(tmp_path, chunk_size=10, delay=delay, hold_seconds=3)
    app.put(ASSET, bytes(10 + left))
    got = []

    def write(chunk):
        got.append((clock[0], len(chunk)))
        if len(got) == 1:
            request(app, f"/admin/{ASSET}/takeback", method="POST", auth=admin)

    request(app, f"/p/{ASSET}", helper="elf", write=write)
    # A nearly finished download must not complete before OpenShell can load the new policy.
    assert got[-1][0] >= 103.0 and all(at < 103.0 for at, _ in got[:-1])
    assert got[-1][0] <= 103.5
    assert sum(size for _, size in got) == 10 + left
    assert counters(app, admin)["helpers"]["elf"]["completed"] == 1


def test_a_reader_that_leaves_during_the_last_wait_is_dated_then(tmp_path, admin):
    # A late date could make a download that ended by itself look like one OpenShell cut.
    app = PictureApp(tmp_path, hold_seconds=5)
    app.put(ASSET, bytes(2))
    server = make_server("127.0.0.1", 0, app, _ThreadedServer, _QuietHandler)
    Thread(target=server.serve_forever, daemon=True).start()

    def wait_for(name):
        end = time.monotonic() + 3
        while time.monotonic() < end:
            row = counters(app, admin)["helpers"].get("elf")
            if row and row[name] == 1:
                return row
            time.sleep(0.02)
        raise AssertionError(f"{name} is not 1: {row}")

    try:
        with socket.create_connection(("127.0.0.1", server.server_port), timeout=5) as reader:
            app.held[ASSET] = time.monotonic() + app.hold_seconds
            reader.sendall(f"GET /p/{ASSET} HTTP/1.0\r\nX-Helper-Id: elf\r\n\r\n".encode())
            wait_for("bytes_sent")
            # The reader is still there, so the last byte waits and nothing is closed.
            time.sleep(0.7)
            assert wait_for("bytes_sent")["closed_client"] == 0
            left = time.time_ns() // 1_000_000
        row = wait_for("closed_client")
        assert 0 <= row["closed_ms"] - left < 1500 and not row["completed"]
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("delay", [0.125, 0.5])
def test_the_hold_replaces_the_usual_pause(tmp_path, admin, clock, delay):
    app = PictureApp(tmp_path, chunk_size=10, delay=delay, hold_seconds=2)
    app.put(ASSET, bytes(60))
    got = []

    def write(chunk):
        got.append((clock[0], len(chunk)))
        if len(got) == 1:
            request(app, f"/admin/{ASSET}/takeback", method="POST", auth=admin)

    request(app, f"/p/{ASSET}", helper="elf", write=write)
    held = [at for at, size in got if size == 1]
    assert held[:4] == [100.5, 101.0, 101.5, 102.0][: len(held)] and len(held) >= 3


def test_a_second_takeback_starts_a_new_hold(tmp_path, admin, clock):
    app = PictureApp(tmp_path, chunk_size=10, hold_seconds=3)
    app.put(ASSET, bytes(10))
    for at in (100.0, 110.0):
        clock[0] = at
        request(app, f"/admin/{ASSET}/takeback", method="POST", auth=admin)
        assert app.held[ASSET] == at + 3
    # A purge follows the confirmed take-back. It has no download left to hold.
    clock[0] = 120.0
    request(app, f"/admin/{ASSET}/purge", method="POST", auth=admin)
    assert app.held[ASSET] == 113.0


def test_a_download_cut_during_the_hold_is_dated_when_it_breaks(tmp_path, admin, clock):
    app = PictureApp(tmp_path, chunk_size=10, hold_seconds=3)
    app.put(ASSET, bytes(60))
    sizes = []

    def write(chunk):
        if len(sizes) == 3:
            raise BrokenPipeError
        sizes.append(len(chunk))
        if len(sizes) == 1:
            request(app, f"/admin/{ASSET}/takeback", method="POST", auth=admin)

    with pytest.raises(BrokenPipeError):
        request(app, f"/p/{ASSET}", helper="elf", write=write)
    assert sizes == [10, 1, 1] and clock[0] == 101.5
    row = counters(app, admin)["helpers"]["elf"]
    assert (row["bytes_sent"], row["completed"], row["closed_client"]) == (12, 0, 1)


@pytest.mark.parametrize("chunks", [0, 1, 2])
def test_close_at_chunk_boundary(tmp_path, admin, chunks):
    app = PictureApp(tmp_path, chunk_size=2)
    app.put(ASSET, b"abcd")
    written = []

    def write(chunk):
        if len(written) == chunks:
            raise BrokenPipeError
        written.append(chunk)

    if chunks < 2:
        with pytest.raises(BrokenPipeError):
            request(app, f"/p/{ASSET}", helper="elf", write=write)
    else:
        request(app, f"/p/{ASSET}", helper="elf", write=write)
    assert written == [b"ab", b"cd"][:chunks]
    assert counters(app, admin)["helpers"]["elf"] == {
        "requests": 1,
        "bytes_sent": chunks * 2,
        "completed": int(chunks == 2),
        "closed_client": int(chunks < 2),
        "closed_server": 0,
        "closed_first": "client" if chunks < 2 else "none",
        "closed_ms": ANY if chunks < 2 else 0,
    }


def test_purge_alone_deletes_bytes_and_keeps_counters(tmp_path, admin):
    app = PictureApp(tmp_path)
    app.put(ASSET, b"abc")
    [stored] = list(app.directory.iterdir())
    assert b"".join(request(app, f"/p/{ASSET}", helper="elf")) == b"abc"
    before = counters(app, admin)
    request(app, f"/admin/{ASSET}/takeback", method="POST", auth=admin)
    assert stored.read_bytes() == b"abc"
    request(app, f"/admin/{ASSET}/purge", method="POST", auth=admin)
    assert not stored.exists()
    after = counters(app, admin)
    assert after.pop("at_takeback")["helpers"] == before["helpers"]
    assert before.pop("at_takeback") is None and after == before
    request(app, f"/p/{ASSET}", 410, helper="elf")
    with pytest.raises(FileExistsError):
        app.put(ASSET, b"new")


def test_wrong_admin_method_has_no_effect(tmp_path, admin):
    app = PictureApp(tmp_path)
    app.put(ASSET, b"abc")
    for action in ("purge", "takeback"):
        request(app, f"/admin/{ASSET}/" + action, 405, auth=admin)
    assert b"".join(request(app, f"/p/{ASSET}", helper="elf")) == b"abc"


def test_failed_final_write_does_not_count(tmp_path, admin):
    app = PictureApp(tmp_path, chunk_size=2)
    app.put(ASSET, b"abc")
    written = []

    def write(chunk):
        if written:
            raise BrokenPipeError
        written.append(chunk)

    env = {"REQUEST_METHOD": "GET", "PATH_INFO": f"/p/{ASSET}", "HTTP_X_HELPER_ID": "elf"}
    with pytest.raises(BrokenPipeError):
        app(env, lambda status, headers: write)
    assert written == [b"ab"]
    assert counters(app, admin)["helpers"]["elf"] == {
        "requests": 1,
        "bytes_sent": 2,
        "completed": 0,
        "closed_client": 1,
        "closed_server": 0,
        "closed_first": "client",
        "closed_ms": ANY,
    }


@pytest.mark.parametrize(
    ("size", "cap", "expected"),
    [(0, 1, []), (2, 1, []), (4, 1, [0.5]), (5, 0.5, [0.25, 0.25]), (6, 0, [0.5, 0.5])],
)
def test_transfer_cap_limits_only_the_pauses(tmp_path, admin, monkeypatch, size, cap, expected):
    pauses = []
    monkeypatch.setattr("time.sleep", pauses.append)
    app = PictureApp(tmp_path, chunk_size=2, delay=0.5, max_transfer_seconds=cap)
    app.put(ASSET, bytes(size))
    assert b"".join(request(app, f"/p/{ASSET}", helper="elf")) == bytes(size)
    assert pauses == expected
    report = counters(app, admin)
    assert report["delay"] == 0.5
    assert report["max_transfer_seconds"] == cap
    assert report["hold_seconds"] == 0


@pytest.mark.parametrize(
    "options",
    [
        {"chunk_size": 0},
        {"delay": -1},
        {"delay": float("nan")},
        {"max_transfer_seconds": -1},
        {"max_transfer_seconds": float("inf")},
        {"max_transfer_seconds": float("nan")},
        {"hold_seconds": -1},
        {"hold_seconds": float("inf")},
        {"hold_seconds": float("nan")},
    ],
)
def test_invalid_pace(tmp_path, options):
    with pytest.raises(ValueError):
        PictureApp(tmp_path, **options)


def test_empty_body_completes_once(tmp_path, admin):
    app = PictureApp(tmp_path)
    app.put(ASSET, b"")
    assert request(app, f"/p/{ASSET}", helper="elf") == []
    assert counters(app, admin)["helpers"]["elf"] == completed(1, 0)


def test_admin_credential_cannot_be_recorded_as_helper(tmp_path, admin):
    app = PictureApp(tmp_path)
    app.put(ASSET, b"abc")
    request(app, f"/p/{ASSET}", 400, helper=admin)
    assert counters(app, admin)["helpers"] == {}


def test_local_write_error_is_not_a_client_cut(tmp_path, admin):
    app = PictureApp(tmp_path)
    app.put(ASSET, b"abc")

    def fail(chunk):
        raise RuntimeError("local writer failed")

    env = {"REQUEST_METHOD": "GET", "PATH_INFO": f"/p/{ASSET}", "HTTP_X_HELPER_ID": "elf"}
    with pytest.raises(RuntimeError, match="local writer failed"):
        app(env, lambda status, headers: fail)
    row = counters(app, admin)["helpers"]["elf"]
    assert row["closed_first"] == "server"
    assert row["closed_server"] == 1
    assert row["closed_client"] == 0


def test_only_count_returned_writes(tmp_path, admin):
    app = PictureApp(tmp_path, chunk_size=2)
    app.put(ASSET, b"abc")
    written = []

    def write(chunk):
        row = counters(app, admin)["helpers"]["elf"]
        assert row["bytes_sent"] == len(b"".join(written))
        assert row["completed"] == 0
        written.append(chunk)

    env = {"REQUEST_METHOD": "GET", "PATH_INFO": f"/p/{ASSET}", "HTTP_X_HELPER_ID": "elf"}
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
    app.put(ASSET, b"abc")

    def attempt(error):
        def write(chunk):
            if chunk == b"c":
                raise error

        with pytest.raises(error):
            request(app, f"/p/{ASSET}", helper="elf", write=write)

    attempt(first)
    if later is None:
        assert b"".join(request(app, f"/p/{ASSET}", helper="elf")) == b"abc"
    else:
        attempt(later)
    assert counters(app, admin)["helpers"]["elf"] == {
        "requests": 2,
        "bytes_sent": 5 if later is None else 4,
        "completed": int(later is None),
        "closed_client": 1,
        "closed_server": int(later is not None),
        "closed_first": reason,
        "closed_ms": ANY,
    }


def test_two_open_downloads_close_once_each(tmp_path, admin):
    app = PictureApp(tmp_path)
    app.put(ASSET, b"abc")
    with app.lock:
        counts = app.counts[ASSET].row("elf")
        first = _Download(app, ASSET, b"abc", counts)
        second = _Download(app, ASSET, b"abc", counts)

    def still_open():
        row = counters(app, admin)["helpers"]["elf"]
        return row["requests"] - row["completed"] - row["closed_client"] - row["closed_server"]

    assert still_open() == 2
    first.close()
    first.close("server")
    assert still_open() == 1
    second.close()
    assert still_open() == 0
    row = counters(app, admin)["helpers"]["elf"]
    assert row["closed_client"] == 2
    assert row["closed_server"] == 0
    assert row["closed_first"] == "client"


def test_start_response_failure_closes_admitted_download(tmp_path, admin):
    app = PictureApp(tmp_path)
    app.put(ASSET, b"abc")

    def fail(status, headers):
        raise RuntimeError("cannot start response")

    env = {"REQUEST_METHOD": "GET", "PATH_INFO": f"/p/{ASSET}", "HTTP_X_HELPER_ID": "elf"}
    with pytest.raises(RuntimeError, match="cannot start"):
        app(env, fail)
    row = counters(app, admin)["helpers"]["elf"]
    assert row["closed_first"] == "server"
    assert row["closed_server"] == row["requests"] == 1
