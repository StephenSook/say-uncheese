"""Check the live probe against answers served from memory, without a socket."""

from datetime import UTC, datetime, timedelta

import pytest

from scripts import live_probe as probe

SHA = "a" * 40
PAGE = f'<html><meta name="say-uncheese-build" content="{SHA}-x-1"></html>'.encode()
MARK = f"{SHA}-x-1"
PICTURE = probe.PNG + b"\0\0\0\rIHDR" + b"\0" * 20_000
NOW = datetime(2026, 12, 21, tzinfo=UTC)


def site(**broken):
    """Answer like the live hosts. Each keyword replaces the answer for one path suffix."""

    def get(url):
        for suffix, answer in broken.items():
            if url.endswith(suffix.replace("_", "/").replace("dot", ".")):
                if isinstance(answer, Exception):
                    raise answer
                return answer
        if url.endswith("/preview.png"):
            return 200, "image/png", PICTURE
        if url.endswith("/status.json"):
            return 200, "application/json", b'{"workshops_open": 0}'
        if url.startswith(probe.API) and url.endswith("/health"):
            return 200, "application/json", b'{"ok": true}'
        if url.endswith("/health"):
            return 200, "text/plain", b"ok"
        return 200, "text/html; charset=utf-8", PAGE

    return get


def test_all_hosts_good():
    report = probe.run(get=site(), now=NOW)
    assert report["result"] == "PASS"
    assert len(report["checks"]) == 10
    assert set(report["builds"].values()) == {MARK}
    assert len(report["builds"]) == 4


@pytest.mark.parametrize(
    ("broken", "error"),
    [
        ({"_judge": (200, "text/html", b"<html>no mark</html>")}, "no build mark"),
        ({"_judge": (302, "text/html", b"")}, "status 302"),
        ({"_judge": (200, "application/json", PAGE)}, "not an HTML page"),
        ({"_previewdotpng": (200, "image/png", b"<html>")}, "not the share picture"),
        ({"_previewdotpng": (200, "image/png", probe.PNG)}, "not the share picture"),
        (
            {"_previewdotpng": (200, "image/png", probe.PNG + b"\0" * 20_000)},
            "not the share picture",
        ),
        ({"_statusdotjson": (200, "application/json", b'{"workshops_open": -1}')}, "no room count"),
        (
            {"_statusdotjson": (200, "application/json", b'{"workshops_open": true}')},
            "no room count",
        ),
        (
            {"_statusdotjson": (200, "application/json", b'{"workshops_open": 0, "x": 1}')},
            "no room count",
        ),
        ({"_statusdotjson": (200, "application/json", b"{}")}, "no room count"),
        ({"_statusdotjson": (200, "application/json", b"[1]")}, "no room count"),
        ({"_statusdotjson": (502, "text/html", b"")}, "status 502"),
        ({"_health": (200, "text/plain", b"down")}, "health is not ok"),
        ({"_health": (200, "application/json", b'{"ok": 1}')}, "health is not ok"),
        ({"_health": (200, "application/json", b'{"ok": true, "x": 1}')}, "health is not ok"),
        ({"_health": OSError("refused")}, "request failed: OSError"),
    ],
)
def test_each_bad_answer_fails_by_name(broken, error):
    report = probe.run(get=site(**broken), now=NOW)
    assert report["result"] == "FAIL"
    assert error in [c["error"] for c in report["checks"] if not c["ok"]]


@pytest.mark.parametrize(
    ("page", "suffix", "mark"),
    [
        (1, "/", "b" * 40 + "-x-1"),
        (0, "/judge", "b" * 40 + "-x-1"),
        (1, "/judge", SHA + "-x-2"),
    ],
)
def test_any_page_on_another_build_fails(page, suffix, mark):
    other = PAGE.replace(MARK.encode(), mark.encode())

    def get(url):
        if url == probe.PAGES[page] + suffix:
            return 200, "text/html", other
        return site()(url)

    report = probe.run(get=get, now=NOW)
    assert report["result"] == "FAIL"
    assert report["checks"][-1]["error"] == "pages serve different builds"


def test_a_probe_that_checked_too_little_never_passes():
    report = probe.run(pages=(), get=site(), now=NOW)
    assert all(c["ok"] for c in report["checks"])
    assert report["result"] == "FAIL"


def test_retired_after_the_judging_window():
    report = probe.run(get=site(_health=OSError("down")), now=probe.RETIRE_AFTER)
    assert report["result"] == "retired"
    assert report["checks"] == []
    # Jan 7 is the day winners are named. It is covered in every US time zone.
    hawaii_end_of_jan_7 = datetime(2027, 1, 8, 10, tzinfo=UTC)
    assert probe.RETIRE_AFTER > hawaii_end_of_jan_7
    last = probe.run(get=site(), now=probe.RETIRE_AFTER - timedelta(seconds=1))
    assert last["result"] == "PASS"


def test_wrong_url_keeps_all_ten_checks_and_asks_only_that_url():
    asked = []

    def get(url):
        asked.append(url)
        return 404, "text/html", b""

    report = probe.run(get=get, now=NOW, send_to="https://example.org/proof")
    assert asked == ["https://example.org/proof"] * 10
    assert len(report["checks"]) == 10 and report["result"] == "FAIL"
    assert {c["error"] for c in report["checks"]} == {"status 404"}


@pytest.mark.parametrize("url", ["http://example.org", "https://", "https://x.org/?a=1", "ftp://x"])
def test_wrong_url_must_be_plain_https(url, capsys):
    assert probe.main(["--wrong-url", url]) == 1
    assert "must be a plain https URL" in capsys.readouterr().out
