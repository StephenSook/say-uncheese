"""Exercise the visitor through urllib without opening a socket."""

import json
import secrets
from datetime import UTC, datetime
from email.message import Message
from io import BytesIO
from threading import Event
from time import monotonic
from urllib.request import HTTPSHandler
from urllib.response import addinfourl

import pytest

from services.api.images import validate_png


class Site:
    def __init__(self):
        self.now = 0
        self.timeout = 10
        self.calls = []
        self.waits = []
        self.wid = secrets.token_urlsafe(16)
        self.token = secrets.token_urlsafe()
        self.asset = secrets.token_urlsafe()
        self.rooms = 0
        self.taken = None
        self.refusals = None  # with `taken`, how many creates are refused before one works
        self.opening = 0
        self.boot = "granting"
        self.events = [
            [],
            [(1, "card.queued")],
            [(2, "workshop.ready"), (3, "access.requested")],
        ]
        self.taking_back = False
        self.pending = 1
        self.status = "complete"
        self.error = None

    def sleep(self, seconds):
        assert 0 < seconds <= self.timeout - self.now
        self.now += seconds

    def open(self, req):
        assert 0 < req.timeout <= self.timeout - self.now
        self.waits.append(req.timeout)
        self.now += 0.125
        path = req.selector
        route = path.removeprefix("/v1/workshops/" + self.wid)
        self.calls.append((req.host, route))
        assert req.host == "api.example"
        auth = req.get_header("Authorization")
        if route in ("/status.json", "/v1/workshops"):
            assert auth is None
        else:
            assert auth == "Bearer " + self.token
        if route.startswith(("/status", "/events", "/receipt")):
            assert req.get_method() == "GET" and req.data is None
        else:
            assert req.get_method() == "POST"
            if route == "/picture":
                assert req.get_header("Content-type") == "image/png"
                assert validate_png(req.data) == req.data
            else:
                assert req.get_header("Content-type") == "application/json"
                assert req.data == b"{}"

        headers = Message()
        code = 200
        if route == "/status.json":
            body = {"workshops_open": self.rooms}
            if self.taken and len(self.calls) > 2:
                self.opening -= 1
                body["workshops_open"] = int(self.opening < 0)
            if self.error == "duplicate":
                body = b'{"workshops_open":1,"workshops_open":0}'
        elif route == "/v1/workshops":
            code = 201
            body = {"workshop_id": self.wid, "token": self.token}
            if self.taken is not None and self.refusals != 0:
                code, self.rooms = 503, self.taken
                body = {"error": "busy", "fix": self.asset}
                if self.refusals is not None:
                    self.refusals -= 1
        elif route == "/picture":
            body = {"asset_id": self.asset}
        elif route == "/grant":
            body = {"granted": True}
        elif route.startswith("/events?"):
            body = "".join(
                json.dumps({"seq": seq, "name": name, "data": {}}) + "\n"
                for seq, name in self.events.pop(0)
            ).encode()
        elif route == "/receipt":
            if self.error == "redirect":
                headers["Location"] = "https://other.invalid/" + self.asset
                code = 302
            elif self.error == "transport":
                raise OSError(self.token, self.wid, self.asset)
            elif self.error == "late":
                self.now = self.timeout
            if self.taking_back:
                self.pending -= 1
                body = {"state": "taking_back"}
                if self.pending < 0:
                    body = {"state": "done", "takeback": "complete"}
            else:
                body = {"state": self.boot, "detail": self.asset}
        elif route == "/takeback":
            self.taking_back = True
            body = {"status": self.status}
        else:
            pytest.fail("Unexpected request")
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        response = addinfourl(BytesIO(data), headers, req.full_url, code)
        response.msg = "test"
        return response

    @property
    def routes(self):
        return [route for _, route in self.calls]


@pytest.fixture
def site():
    return Site()


@pytest.fixture
def run(site, monkeypatch, tmp_path, capsys):
    def exercise(result, exit_code):
        from scripts import live_canary

        monkeypatch.setattr(HTTPSHandler, "https_open", lambda handler, req: site.open(req))
        monkeypatch.setattr(live_canary, "monotonic", lambda: site.now)
        monkeypatch.setattr(live_canary, "sleep", site.sleep)
        path = tmp_path / "report.json"
        args = ["--api", "https://api.example/", "--timeout", str(site.timeout)]
        start = datetime.now(UTC)
        code = live_canary.main([*args, "--json", str(path)])
        out, err = capsys.readouterr()
        raw = path.read_text()
        if any(value in out + err + raw for value in (site.wid, site.token, site.asset)):
            pytest.fail("Private response data escaped")
        assert code == exit_code and not err
        report = json.loads(raw)
        assert report.keys() == {"started_utc", "steps", "result"}
        stamp = datetime.fromisoformat(report["started_utc"])
        assert stamp.tzinfo == UTC and start <= stamp <= datetime.now(UTC)
        assert report["result"] == result
        assert all(isinstance(t, int | float) and t >= 0 for t in report["steps"].values())
        return out.splitlines(), report["steps"]

    return exercise


def test_visitor_takes_back_without_approval(site, run):
    lines, steps = run("PASS", 0)
    assert site.routes == [
        "/status.json",
        "/v1/workshops",
        "/picture",
        "/grant",
        "/events?after=0&wait=1",
        "/receipt",
        "/events?after=0&wait=1",
        "/receipt",
        "/events?after=1&wait=1",
        "/receipt",
        "/takeback",
        "/receipt",
        "/receipt",
    ]
    assert list(steps) == ["status", "create", "picture", "grant", "ready", "takeback"]
    assert steps["ready"] == 0.625  # Five fake calls from grant acknowledgement to the event.
    assert lines[:-1] == [f"{name} {seconds:.3f}s" for name, seconds in steps.items()]
    assert lines[-1] == f"PASS canary {site.now:.3f}s"


@pytest.mark.parametrize("rooms", [1, False, "0"])
def test_busy_never_creates(site, run, rooms):
    site.rooms = rooms
    lines, _ = run("BUSY", 3)
    assert lines[-1] == "BUSY"
    assert site.routes == ["/status.json"]


def test_busy_when_another_visitor_is_faster(site, run):
    site.taken = 1
    lines, _ = run("BUSY", 3)
    assert lines[-1] == "BUSY"
    assert site.routes == ["/status.json", "/v1/workshops", "/status.json"]


def test_busy_while_the_workshop_of_another_visitor_is_starting(site, run):
    site.taken, site.opening = 1, 2
    lines, _ = run("BUSY", 3)
    assert lines[-1] == "BUSY"
    assert site.routes == ["/status.json", "/v1/workshops", *["/status.json"] * 3]


def test_refusal_without_a_visitor_is_a_failure(site, run):
    # A worker that is down or stuck in cleanup must not look like a busy site.
    from scripts.live_canary import WARM_LIMIT

    site.taken, site.timeout = 0, 900
    lines, _ = run("FAIL", 1)
    assert lines[-1] == "FAIL create: refused, but no workshop is open"
    creates = site.routes.count("/v1/workshops")
    assert creates > 1 and site.routes.count("/status.json") == 1 + 5 * creates
    assert WARM_LIMIT <= site.now < WARM_LIMIT + 60


def test_a_ready_room_that_is_still_starting_is_waited_for(site, run):
    # After a worker start or a visit, the next ready room keeps the slot for minutes.
    site.taken, site.refusals, site.timeout = 0, 8, 900
    lines, _ = run("PASS", 0)
    assert lines[-1].startswith("PASS canary")
    assert site.routes.count("/v1/workshops") == 9


def test_the_wait_outlasts_the_worker_limit_for_a_starting_room():
    from scripts.live_canary import WARM_LIMIT
    from services.workshop import service

    assert WARM_LIMIT > service._SPARE_START + service._RETRY_DELAY


def test_real_alarm_stops_a_visit_that_hangs(monkeypatch, capsys):
    from scripts import live_canary

    monkeypatch.setattr(live_canary.Canary, "visit", lambda probe: Event().wait(5))
    start = monotonic()
    assert live_canary.main(["--api", "https://api.example", "--timeout", "0.05"]) == 1
    assert monotonic() - start < 2
    assert capsys.readouterr().out == "FAIL status: deadline exceeded\n"


def test_ambiguous_status_never_creates(site, run):
    site.error = "duplicate"
    lines, _ = run("FAIL", 1)
    assert lines[-1] == "FAIL status: invalid response"
    assert site.routes == ["/status.json"]


@pytest.mark.parametrize("events", [[], [(1, "workshop.ready")]])
def test_failed_boot_stops_after_first_poll(site, run, events):
    site.boot = "failed"
    site.events = [events]
    lines, _ = run("FAIL", 1)
    assert lines[-1] == "FAIL ready: workshop failed"
    assert site.routes[4:] == ["/events?after=0&wait=1", "/receipt"]


@pytest.mark.parametrize("seq", [1, 3])
def test_event_gap_or_duplicate_even_after_ready(site, run, seq):
    site.events = [[(1, "workshop.ready"), (seq, "card.queued")]]
    lines, _ = run("FAIL", 1)
    assert lines[-1] == "FAIL ready: event gap"
    assert not site.taking_back


def test_only_the_takeback_may_use_the_whole_deadline(site, run):
    # The worker can need more than two minutes to prove each helper's take-back.
    site.timeout = 900
    run("PASS", 0)
    waits = {}
    for route, wait in zip(site.routes, site.waits, strict=True):
        waits[route] = max(wait, waits.get(route, 0))
    assert waits.pop("/takeback") > 800 and set(waits.values()) == {120}


@pytest.mark.parametrize("status", ["incomplete", "superseded", None])
def test_a_take_back_that_needs_a_second_try_fails(site, run, status):
    # The receipt can turn complete after a later try. The visitor saw the first answer.
    site.status = status
    lines, _ = run("FAIL", 1)
    assert lines[-1] == "FAIL takeback: take-back not complete"
    assert site.routes[-1] == "/takeback"


def test_takeback_deadline_includes_receipt_polls(site, run):
    site.pending = 100
    lines, _ = run("FAIL", 1)
    assert lines[-1] == "FAIL takeback: deadline exceeded"
    assert site.now == site.timeout
    assert site.routes.count("/takeback") == 1
    assert site.routes[-2:] == ["/receipt", "/receipt"]


def test_late_response_stops_before_next_request(site, run):
    site.error = "late"
    lines, _ = run("FAIL", 1)
    assert lines[-1] == "FAIL ready: deadline exceeded"
    assert site.routes[4:] == ["/events?after=0&wait=1", "/receipt"]


@pytest.mark.parametrize("error", ["transport", "redirect"])
def test_request_error_is_private_and_never_follows_redirect(site, run, error):
    site.error = error
    lines, _ = run("FAIL", 1)
    assert lines[-1] == "FAIL ready: request failed"
    assert site.calls[-1] == ("api.example", "/receipt")
    assert len(site.calls) == 6
