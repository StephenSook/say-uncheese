import json
import stat
import subprocess
import sys
import threading
import time
from contextlib import closing
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

import pytest

from services.broker import helpers as hp
from services.broker.grants import Approved, Refused, Shown
from services.broker.openclaw_profile import TurnStopped
from services.ledger.ledger import Ledger

PICTURE = b"\x89PNG drawing bytes"
PICTURE_SHA = sha256(PICTURE).hexdigest()
HOST = "pictures.203-0-113-7.sslip.io"
NODE = "88f2978a3e7c"


def job(**kw):
    base = dict(
        job_id="card-a-1",
        helper_id="helper-a",
        session_key="agent:main:helper-a",
        asset_id="drawing-1",
        asset_sha256=PICTURE_SHA,
        recipe_id="globe-v1",
    )
    return hp.CardJob(**(base | kw))


def done(stdout="", rc=0, stderr=""):
    return subprocess.CompletedProcess([], rc, stdout=stdout, stderr=stderr)


def reply(text, session_id=None):
    meta = {"durationMs": 5}
    if session_id is not None:
        meta["agentMeta"] = {"sessionId": session_id}
    return done(json.dumps({"payloads": [{"text": text}], "meta": meta}))


def shown(chunk="c1", path="/p/drawing-1", refusal=None):
    return Shown(chunk, "secret-review-token", "GET " + str(path), "ab" * 32, refusal, path)


@pytest.mark.parametrize(
    "field,value",
    [
        ("job_id", "A"),
        ("helper_id", "bad id"),
        ("session_key", "agent:other:x"),
        ("asset_id", "../x"),
        ("asset_sha256", "AB" * 32),
        ("recipe_id", "tag-v1"),
    ],
)
def test_card_job_refuses_bad_fields(field, value):
    with pytest.raises(ValueError):
        job(**{field: value})


@pytest.mark.parametrize(
    ("template", "who"),
    [
        ("globe-v1", "a neighbour who just moved in"),
        ("foil-v1", "an old friend who lives far away"),
        ("post-v1", "the person who brings the mail every day"),
    ],
)
def test_greeting_message_uses_only_the_design(template, who):
    message = hp.greeting_message(template)
    assert message == (
        "Use the write-greeting skill. Write one original line for the front of a Christmas "
        f"card to {who}. Check it with the skill's command. If it prints FIX, "
        "correct the line and check again. Make at most three checks. When it prints "
        "GREETING_OK, reply with GREETING: and the line. If no line passes, reply NO_GREETING."
    )
    with pytest.raises((KeyError, ValueError)):
        hp.greeting_message("visitor text")


def test_card_job_message_names_the_job_recipe_and_path_only():
    j = job()
    assert j.picture_path == "/p/drawing-1"
    text = j.message()
    assert "card-a-1" in text and "globe-v1" in text and "--path /p/drawing-1" in text
    assert PICTURE_SHA not in text and HOST not in text


def test_card_job_message_ends_the_job_when_the_picture_is_taken_back():
    text = job().message()
    assert "PICTURE_GONE or CUT" in text and "run nothing else" in text


def test_allow_lines_match_only_this_exact_picture_url():
    log = "\n".join(
        [
            f"x HTTP:GET [INFO] ALLOWED GET https://{HOST}/p/drawing-1 [policy:p]",
            f"x HTTP:GET [MED] DENIED GET https://{HOST}/p/drawing-1 [policy:p]",
            f"x HTTP:GET [INFO] ALLOWED GET https://{HOST}/p/drawing-10 [policy:p]",
            f"x HTTP:GET [INFO] ALLOWED GET http://{HOST}/p/drawing-1 [policy:p]",
            f"x HTTP:GET [INFO] ALLOWED GET https://{HOST}/p/drawing-1",
        ]
    )
    assert len(hp.picture_allow_lines(log, HOST, "/p/drawing-1")) == 2


def test_attempt_folders_are_private_and_never_overwritten(tmp_path):
    a = hp.Attempt(tmp_path, "card-a-1", "S1")
    assert stat.S_IMODE(a.path.stat().st_mode) == 0o700
    a.save("x.json", {"k": 1})
    with pytest.raises(FileExistsError):
        a.save("x.json", {"k": 2})
    with pytest.raises(FileExistsError):
        hp.Attempt(tmp_path, "card-a-1", "S1")
    assert json.loads((a.path / "x.json").read_text()) == {"k": 1}


def test_turn_record_keeps_raw_output_and_parses_the_reply():
    rec = hp.turn_record(reply("CARD_READY"))
    assert rec["reply"] == "CARD_READY" and rec["returncode"] == 0 and "payloads" in rec["stdout"]
    raw = hp.turn_record(done("not json", rc=1, stderr="boom"))
    assert "reply" not in raw and raw["stderr"] == "boom" and raw["returncode"] == 1


def test_a_reply_without_a_payload_list_is_an_empty_reply(tmp_path, ledger):
    raw = '{"payloads":true}'
    assert hp.turn_record(done(raw))["reply"] == ""
    r = runner(tmp_path, ledger, FakeProfile(lambda: done(raw)), FakeIntake(tmp_path))
    assert r.greet(job().session_key, hp.Attempt(tmp_path, "warm"), "globe-v1") is None


@pytest.mark.parametrize(
    ("text", "line"),
    [
        ("GREETING: Welcome home", "Welcome home"),
        ("It passed.\nGREETING:  Welcome home \n", "Welcome home"),
        ("Welcome home", None),
        ("Sorry, I cannot help with that.", None),
        ("NO_GREETING", None),
        ("GREETING: One line\nGREETING: Another line", None),
        ("", None),
    ],
)
def test_greet_reads_only_one_marked_line(tmp_path, ledger, text, line):
    profile = FakeProfile(lambda: reply(text))
    r = runner(tmp_path, ledger, profile, FakeIntake(tmp_path))
    attempt = hp.Attempt(tmp_path, "warm")
    assert r.greet(job().session_key, attempt, "globe-v1") == line
    assert profile.turns[0][1] == hp.greeting_message("globe-v1")
    assert json.loads((attempt.path / "turn-greeting.json").read_text())["reply"] == text


def test_greet_ignores_the_line_of_a_failed_turn(tmp_path, ledger):
    good = reply("GREETING: Welcome home")
    profile = FakeProfile(lambda: done(good.stdout, rc=1))
    r = runner(tmp_path, ledger, profile, FakeIntake(tmp_path))
    assert r.greet(job().session_key, hp.Attempt(tmp_path, "warm"), "globe-v1") is None


class FakeApprover:
    def __init__(self, pending, results=None):
        self._pending = pending
        self.results = list(results or [])
        self.calls = []

    def pending(self, sandbox):
        return self._pending() if callable(self._pending) else self._pending

    def approve(self, sandbox, chunk_id, shown_sha256, picture_path, **extra):
        self.calls.append((sandbox, chunk_id, shown_sha256, picture_path, extra))
        return self.results.pop(0) if self.results else Approved(7)


def lines(path):
    return [json.loads(x) for x in Path(path).read_text().splitlines()]


def yes(shown):
    return hp.Decision(True, "test-fixture:yes")


def test_poll_approves_only_the_jobs_own_path_and_never_logs_the_token(tmp_path):
    refused = Refused("path", "Wrong picture path.", "fix")
    appr = FakeApprover(
        [shown("c0", refusal=refused), shown("c1", "/p/other"), shown("c2")], [Approved(9)]
    )
    w = hp.ApprovalWatcher(appr, "sb-1", "/p/drawing-1", tmp_path / "a.jsonl", decide=yes)
    assert w.poll_once() == Approved(9)
    assert appr.calls == [("sb-1", "c2", "ab" * 32, "/p/drawing-1", {})]
    events = [r["event"] for r in lines(tmp_path / "a.jsonl")]
    assert events == ["draft_refused", "draft_other_path", "approved"]
    assert "secret-review-token" not in (tmp_path / "a.jsonl").read_text()


def test_poll_logs_a_refused_listing_and_a_refused_approval(tmp_path):
    w = hp.ApprovalWatcher(
        FakeApprover(Refused("gateway", "down", "retry")),
        "sb",
        "/p/drawing-1",
        tmp_path / "l",
        decide=yes,
    )
    assert w.poll_once() is None
    appr = FakeApprover([shown()], [Refused("provenance", "no", "again")])
    w2 = hp.ApprovalWatcher(appr, "sb", "/p/drawing-1", tmp_path / "m", decide=yes)
    assert w2.poll_once() is None
    assert [r["event"] for r in lines(tmp_path / "l")] == ["pending_refused"]
    assert [r["event"] for r in lines(tmp_path / "m")] == ["approve_refused"]


def test_watcher_thread_survives_errors_and_stops_after_one_approval(tmp_path):
    state = {"n": 0}

    def pending():
        state["n"] += 1
        if state["n"] == 1:
            raise OSError("flaky gateway")
        return [shown()]

    appr = FakeApprover(pending)
    w = hp.ApprovalWatcher(
        appr, "sb", "/p/drawing-1", tmp_path / "w.jsonl", decide=yes, interval=0.01
    )
    w.start()
    w._thread.join(5)
    w.stop()
    assert w.approved == Approved(7) and len(appr.calls) == 1
    events = [r["event"] for r in lines(tmp_path / "w.jsonl")]
    assert events == ["start", "poll_error", "approved", "stop"]


def test_watcher_refuses_a_bad_picture_path(tmp_path):
    with pytest.raises(ValueError):
        hp.ApprovalWatcher(FakeApprover([]), "sb", "/x/drawing", tmp_path / "x", decide=yes)


class FakeProfile:
    def __init__(self, card_turn, sandboxes=None):
        self.card_turn = card_turn
        self._sandboxes = {"agent:main:helper-a": ["sb-1"]} if sandboxes is None else sandboxes
        self.turns = []

    def agent_turn(self, session_key, message, timeout_s=600):
        self.turns.append((session_key, message))
        if message == hp.WARM_MESSAGE:
            return reply(NODE)
        return self.card_turn()

    def sandboxes(self):
        return self._sandboxes


class FakeGateway:
    def __init__(self, node=NODE, log=""):
        self.node = node
        self.log = log
        self.sandboxes = []

    def exec(self, name, *cmd, timeout=120.0):
        if cmd[0] == "python3":
            return done(rc=1)
        assert cmd == ("uname", "-n")
        return done(self.node + "\n")

    def logs(self, name, n=2000):
        return self.log

    def supervisor_ocsf_events(self, name):
        assert name in self.sandboxes
        return [{"class_uid": 4002}]


class FakeIntake:
    def __init__(self, root):
        self.root = Path(root)
        self.registered = []
        self.card = None

    def register(self, job_id, helper_id, picture_path, recipes, sandbox_id, *, greeting=None):
        assert greeting is None
        self.registered.append((job_id, helper_id, picture_path, list(recipes), sandbox_id))

    def store(self, png=b"card png", photo=PICTURE_SHA, digest=None):
        path = self.root / "card.png"
        path.write_bytes(png)
        self.card = {
            "version": 1,
            "recipe_id": "globe-v1",
            "card_sha256": digest or sha256(png).hexdigest(),
            "photo_sha256": photo,
            "path": str(path),
        }

    def cards(self, job_id):
        return [self.card] if self.card else []

    def requests(self, job_id):
        return [{"job_id": job_id, "kind": "plan"}]


def runner(tmp_path, ledger, profile, intake, gateway=None, approver=None):
    allow = f"x HTTP:GET [INFO] ALLOWED GET https://{HOST}/p/drawing-1 [policy:p]"
    return hp.HelperRunner(
        profile=profile,
        gateway=gateway or FakeGateway(log=allow),
        intake=intake,
        ledger=ledger,
        approver=approver or FakeApprover([shown()]),
        counters=lambda asset: {"helpers": {"helper-a": {"requests": 1}}},
        picture_host=HOST,
        evidence_root=tmp_path / "attempts",
        decide=yes,
        approve_interval=0.01,
    )


@pytest.fixture
def ledger(tmp_path):
    with closing(Ledger(tmp_path / "ledger.sqlite")) as db:
        db.grant(PICTURE_SHA)
        yield db


@pytest.mark.parametrize("mirrored", [True, False])
@pytest.mark.parametrize(
    "count,expected", [(3, (3, 10)), (0, (0, 10)), (None, (None, None)), (True, (None, None))]
)
def test_picture_counts_come_from_this_attempts_worker(tmp_path, ledger, mirrored, count, expected):
    fixture = Path(__file__).parents[2] / "sandbox/card-worker/tests/picture-state.json"
    state = tmp_path / "workspace/say-uncheese-card-a-1.json"
    state.parent.mkdir()
    state.write_bytes(fixture.read_bytes())  # A previous attempt must not count.

    class LocalGateway(FakeGateway):
        def exec(self, name, *cmd, timeout=120.0):
            if cmd[0] != "python3":
                return super().exec(name, *cmd, timeout=timeout)
            assert not mirrored
            assert name == "sb-1" and cmd[-1] == f"/sandbox/workspace/{state.name}"
            return subprocess.run(
                [sys.executable, *cmd[1:-1], state], text=True, capture_output=True, timeout=timeout
            )

    def card_turn():
        if count is not None:
            data = fixture.read_bytes()
            if count != 3:
                data = json.dumps(json.loads(data) | {"picture_bytes_received": count}).encode()
            state.write_bytes(data)
        return reply("CUT")

    r = runner(tmp_path, ledger, FakeProfile(card_turn), FakeIntake(tmp_path), LocalGateway())
    if mirrored:
        r.profile.dir = tmp_path
    r.counters = lambda _: {"helpers": {"helper-a": {"bytes_sent": 8}}}
    result = r.make_card(job())
    assert (result.picture_bytes_received, result.picture_bytes_declared) == expected
    for filename in ("job.json", "summary.json"):
        saved = json.loads((Path(result.attempt) / filename).read_text())
        assert (saved["picture_bytes_received"], saved["picture_bytes_declared"]) == expected
        if filename == "job.json":
            assert saved["job_id"] == job().job_id
            assert saved["asset_sha256"] == PICTURE_SHA


def test_make_card_records_the_intake_card_in_the_ledger(tmp_path, ledger):
    intake = FakeIntake(tmp_path)

    def card_turn():
        intake.store()
        return reply("CARD_READY")

    profile = FakeProfile(card_turn)
    r = runner(tmp_path, ledger, profile, intake)
    result = r.make_card(job(), stamp="S1")
    assert result.errors == []
    assert intake.registered == [("card-a-1", "helper-a", "/p/drawing-1", ["globe-v1"], NODE)]
    assert result.ledger_digest_matches and result.card_sha256 == sha256(b"card png").hexdigest()
    assert ledger.version_digest(result.ledger_version) == result.card_sha256
    assert result.approved and result.policy_version == 7
    assert result.picture_allow_lines == 1 and result.reply == "CARD_READY"
    assert hp.origin_requests(result.origin) == 1
    assert [t[1] for t in profile.turns] == [hp.WARM_MESSAGE, job().message()]
    folder = Path(result.attempt)
    for name in (
        "job.json",
        "turn-warm.json",
        "turn-card.json",
        "approvals.jsonl",
        "intake-cards.json",
        "sandbox-logs.txt",
        "ocsf-events.json",
        "origin-counters.json",
        "summary.json",
    ):
        assert (folder / name).is_file(), name
    assert json.loads((folder / "intake-cards.json").read_text()) == result.cards
    assert json.loads((folder / "origin-counters.json").read_text()) == result.origin
    assert json.loads((folder / "summary.json").read_text()) == asdict(result)


@pytest.mark.parametrize(
    "store,error",
    [
        (None, "the intake holds no card for this job"),
        ({"photo": None}, "the card was made without the picture"),
        ({"photo": "cd" * 32}, "the card holds a different picture than this job's"),
        ({"digest": "ef" * 32}, "intake card bytes do not match the intake digest"),
    ],
)
def test_make_card_reports_each_bad_outcome_and_never_records_it(tmp_path, ledger, store, error):
    intake = FakeIntake(tmp_path)

    def card_turn():
        if store is not None:
            intake.store(**store)
        return reply("CARD_READY")

    result = runner(tmp_path, ledger, FakeProfile(card_turn), intake).make_card(job())
    assert result.errors == [error]
    saved = Path(result.attempt) / "intake-requests.json"
    assert json.loads(saved.read_text()) == intake.requests(job().job_id)
    assert not result.ledger_digest_matches
    assert ledger.version_digest(result.ledger_version) is None


@pytest.mark.parametrize("sandboxes", [{}, {"agent:main:helper-a": ["sb-1", "sb-2"]}])
def test_make_card_needs_exactly_one_sandbox(tmp_path, ledger, sandboxes):
    prof = FakeProfile(lambda: reply("x"), sandboxes=sandboxes)
    with pytest.raises(hp.RunError):
        runner(tmp_path, ledger, prof, FakeIntake(tmp_path)).make_card(job())


@pytest.mark.parametrize("node", ["", "not-hex-name", NODE + "0"])
def test_make_card_refuses_a_bad_nodename_before_registering(tmp_path, ledger, node):
    intake = FakeIntake(tmp_path)
    r = runner(tmp_path, ledger, FakeProfile(lambda: reply("x")), intake, FakeGateway(node=node))
    with pytest.raises(hp.RunError):
        r.make_card(job())
    assert intake.registered == []


def test_watcher_stops_even_when_the_card_turn_crashes(tmp_path, ledger):
    def card_turn():
        raise subprocess.TimeoutExpired("openclaw", 600)

    appr = FakeApprover([])
    r = runner(tmp_path, ledger, FakeProfile(card_turn), FakeIntake(tmp_path), approver=appr)
    with pytest.raises(subprocess.TimeoutExpired):
        r.make_card(job(), stamp="S2")
    log = (tmp_path / "attempts" / "S2-card-a-1" / "approvals.jsonl").read_text()
    assert json.loads(log.splitlines()[-1])["event"] == "stop"


class TranscriptProfile(FakeProfile):
    """A profile whose turns report a session id and whose transcript can be read."""

    def __init__(self, card_turn, fail=False):
        super().__init__(card_turn)
        self.fail = fail
        self.read = []

    def agent_turn(self, session_key, message, timeout_s=600):
        out = super().agent_turn(session_key, message, timeout_s)
        data = json.loads(out.stdout)
        data["meta"]["agentMeta"] = {"sessionId": "sess-1"}
        return done(json.dumps(data))

    def transcript(self, session_id):
        self.read.append(session_id)
        if self.fail:
            raise OSError("database is locked")
        return [{"session_id": session_id, "seq": 1, "event": {"tool": "exec"}}]


@pytest.mark.parametrize("fail", [False, True], ids=["read", "read-fails"])
def test_make_card_keeps_the_agent_transcript(tmp_path, ledger, fail):
    # A failed card is only debuggable from the agent's own tool calls; the
    # gateway deletes its state folder (and OpenClaw's database) at teardown.
    profile = TranscriptProfile(lambda: reply("NO_ACCESS"), fail=fail)
    result = runner(tmp_path, ledger, profile, FakeIntake(tmp_path)).make_card(job())
    assert profile.read == ["sess-1"]  # both turns share one session: read once
    rows = [
        json.loads(line)
        for line in (Path(result.attempt) / "transcript.jsonl").read_text().splitlines()
        if line
    ]
    if fail:
        assert rows == [{"session_id": "sess-1", "transcript_error": "OSError: database is locked"}]
    else:
        assert rows == [{"session_id": "sess-1", "seq": 1, "event": {"tool": "exec"}}]
    assert result.errors == ["the intake holds no card for this job"]


def test_a_stopped_turn_still_saves_its_records(tmp_path, ledger):
    # The receipt reads these files to prove the cut, whatever the helper does next.
    def stopped():
        raise TurnStopped("the host stopped this turn after the take-back")

    profile = TranscriptProfile(stopped)
    run = runner(tmp_path, ledger, profile, FakeIntake(tmp_path))
    run.warm_turn = {"meta": {"agentMeta": {"sessionId": "sess-1"}}}
    version = ledger.queue("globe-v1", [PICTURE_SHA], ledger.revision)
    run.gateway.sandboxes.append("sb-1")
    with pytest.raises(TurnStopped):
        run.make_card(job(), stamp="S3", prepared=(version, "sb-1", NODE))
    attempt = tmp_path / "attempts" / "S3-card-a-1"
    for name in ("job.json", "summary.json", "log-settle.json", "ocsf-events.json"):
        assert (attempt / name).stat().st_size > 0
    summary = json.loads((attempt / "summary.json").read_text())
    assert summary["sandbox"] == "sb-1" and summary["reply"] == ""
    assert summary["errors"][0] == ("TurnStopped: the host stopped this turn after the take-back")
    assert json.loads((attempt / "transcript.jsonl").read_text())["session_id"] == "sess-1"


def test_make_card_without_a_transcript_reader_writes_none(tmp_path, ledger):
    result = runner(tmp_path, ledger, FakeProfile(lambda: reply("NO_ACCESS")), FakeIntake(tmp_path))
    result = result.make_card(job())
    assert not (Path(result.attempt) / "transcript.jsonl").exists()


def test_poll_records_who_decided_each_approval(tmp_path):
    appr = FakeApprover([shown("c2")], [Approved(9)])
    asked = []

    def person(draft):
        asked.append(draft.chunk_id)
        return hp.Decision(True, "person:owner")

    w = hp.ApprovalWatcher(appr, "sb", "/p/drawing-1", tmp_path / "a.jsonl", decide=person)
    assert w.poll_once() == Approved(9) and asked == ["c2"]
    (row,) = lines(tmp_path / "a.jsonl")
    assert row["event"] == "approved" and row["decided_by"] == "person:owner"


def test_a_declined_draft_is_never_approved_or_asked_again(tmp_path):
    appr = FakeApprover([shown("c2")])
    asked = []

    def person(draft):
        asked.append(draft.chunk_id)
        return hp.Decision(False, "person:owner")

    w = hp.ApprovalWatcher(appr, "sb", "/p/drawing-1", tmp_path / "a.jsonl", decide=person)
    assert w.poll_once() is None and w.poll_once() is None
    assert appr.calls == [] and asked == ["c2"]
    assert [(r["event"], r["decided_by"]) for r in lines(tmp_path / "a.jsonl")] == [
        ("declined", "person:owner")
    ]


@pytest.mark.parametrize("by", ["", "   ", None])
def test_a_decision_names_who_decided(by):
    with pytest.raises(ValueError):
        hp.Decision(True, by)


def test_watcher_and_runner_have_no_default_decider(tmp_path, ledger):
    # Approval is a person's decision; nothing approves by default.
    with pytest.raises(TypeError):
        hp.ApprovalWatcher(FakeApprover([]), "sb", "/p/drawing-1", tmp_path / "x")
    with pytest.raises(TypeError):
        hp.HelperRunner(
            profile=None,
            gateway=None,
            intake=None,
            ledger=ledger,
            approver=None,
            counters=None,
            picture_host=HOST,
            evidence_root=tmp_path,
        )


class LaggingGateway(FakeGateway):
    """The gateway's copy of the sandbox log catches up a few reads after the fetch."""

    def __init__(self, log, ready_after):
        super().__init__(log="")
        self.full = log
        self.ready_after = ready_after
        self.reads = 0

    def logs(self, name, n=2000):
        self.reads += 1
        return self.full if self.reads > self.ready_after else "x NET:OPEN pictures"


def test_make_card_waits_for_the_picture_allow_line(tmp_path, ledger):
    intake = FakeIntake(tmp_path)

    output = reply("CARD_READY")
    output.stderr = "worker diagnostic"

    def card_turn():
        intake.store()
        return output

    allow = f"x HTTP:GET [INFO] ALLOWED GET https://{HOST}/p/drawing-1 [policy:p]"
    gw = LaggingGateway(allow, ready_after=2)
    r = runner(tmp_path, ledger, FakeProfile(card_turn), intake, gateway=gw)
    r.log_poll = 0.01
    result = r.make_card(job(), stamp="S1")
    assert result.picture_allow_lines == 1 and gw.reads == 3
    assert allow in (Path(result.attempt) / "sandbox-logs.txt").read_text()
    turn = json.loads((Path(result.attempt) / "turn-card.json").read_text())
    assert (turn["stdout"], turn["stderr"]) == (output.stdout, output.stderr)
    settle = json.loads((Path(result.attempt) / "log-settle.json").read_text())
    assert settle["reads"] == 3 and settle["allow_lines"] == 1


def test_make_card_stops_waiting_at_the_settle_deadline(tmp_path, ledger):
    intake = FakeIntake(tmp_path)

    def card_turn():
        intake.store()
        return reply("CARD_READY")

    gw = LaggingGateway("never", ready_after=10**6)
    r = runner(tmp_path, ledger, FakeProfile(card_turn), intake, gateway=gw)
    r.log_poll, r.log_settle = 0.01, 0.05
    result = r.make_card(job(), stamp="S1")
    assert result.picture_allow_lines == 0 and 2 <= gw.reads < 50


def test_make_card_does_not_wait_when_no_card_arrived(tmp_path, ledger):
    gw = LaggingGateway("never", ready_after=10**6)
    r = runner(
        tmp_path, ledger, FakeProfile(lambda: reply("NO_ACCESS")), FakeIntake(tmp_path), gateway=gw
    )
    r.log_poll, r.log_settle = 0.01, 5.0
    result = r.make_card(job(), stamp="S1")
    assert "the intake holds no card for this job" in result.errors and gw.reads == 1


def test_no_approval_after_stop_even_if_the_person_answers_late(tmp_path):
    asked, release = threading.Event(), threading.Event()

    def slow_person(draft):
        asked.set()
        release.wait(5)
        return hp.Decision(True, "person:owner")

    appr = FakeApprover([shown("c2")])
    w = hp.ApprovalWatcher(appr, "sb", "/p/drawing-1", tmp_path / "a.jsonl", decide=slow_person)
    w.start()
    assert asked.wait(5)
    with pytest.raises(hp.RunError):
        w.stop(timeout=0.05)  # the person has not answered; the job ends anyway
    release.set()
    w._thread.join(5)
    assert appr.calls == [] and w.approved is None
    events = [r["event"] for r in lines(tmp_path / "a.jsonl")]
    assert "decision_after_stop" in events and "approved" not in events


def test_a_refused_approval_is_retried_without_asking_again(tmp_path):
    refused = Refused("gateway", "Gateway request failed.", "retry")
    appr = FakeApprover([shown("c2")], [refused, Approved(9)])
    asked = []

    def person(draft):
        asked.append(draft.shown_sha256)
        return hp.Decision(True, "person:owner")

    w = hp.ApprovalWatcher(appr, "sb", "/p/drawing-1", tmp_path / "a.jsonl", decide=person)
    assert w.poll_once() is None
    assert w.poll_once() == Approved(9)
    assert asked == ["ab" * 32] and len(appr.calls) == 2


def test_a_changed_draft_is_asked_again(tmp_path):
    first = shown("c2")
    changed = Shown(first.chunk_id, "tok", first.summary, "cd" * 32, None, first.path)
    drafts = iter([[first], [changed]])
    appr = FakeApprover(lambda: next(drafts), [Refused("gateway", "x", "y"), Approved(9)])
    asked = []

    def person(draft):
        asked.append(draft.shown_sha256)
        return hp.Decision(True, "person:owner")

    w = hp.ApprovalWatcher(appr, "sb", "/p/drawing-1", tmp_path / "a.jsonl", decide=person)
    assert w.poll_once() is None and w.poll_once() == Approved(9)
    assert asked == ["ab" * 32, "cd" * 32]


@pytest.mark.parametrize("value", ["false", 1, None])
def test_a_decision_is_a_real_yes_or_no(value):
    with pytest.raises(TypeError):
        hp.Decision(value, "person:owner")


def test_decision_rows_carry_the_digest_that_was_shown(tmp_path):
    appr = FakeApprover([shown("c2")], [Approved(9)])
    w = hp.ApprovalWatcher(appr, "sb", "/p/drawing-1", tmp_path / "a.jsonl", decide=yes)
    w.poll_once()
    (row,) = lines(tmp_path / "a.jsonl")
    assert row["event"] == "approved" and row["shown_sha256"] == "ab" * 32
    assert row["path"] == "/p/drawing-1"


def test_concurrent_polls_never_approve_a_declined_draft(tmp_path):
    in_decide, release = threading.Event(), threading.Event()
    answers = iter([False, True])
    asked = []

    def person(draft):
        asked.append(draft.chunk_id)
        answer = next(answers)
        if not answer:
            in_decide.set()
            release.wait(5)
        return hp.Decision(answer, "person:owner")

    appr = FakeApprover([shown("c2")], [Approved(9)])
    w = hp.ApprovalWatcher(appr, "sb", "/p/drawing-1", tmp_path / "a.jsonl", decide=person)
    first = threading.Thread(target=w.poll_once)
    first.start()
    assert in_decide.wait(5)
    second = threading.Thread(target=w.poll_once)
    second.start()
    second.join(0.2)
    release.set()
    first.join(5)
    second.join(5)
    assert appr.calls == [] and asked == ["c2"]


def test_a_new_digest_clears_an_earlier_acceptance(tmp_path):
    a = shown("c2")
    b = Shown(a.chunk_id, "tok", a.summary, "cd" * 32, None, a.path)
    drafts = iter([[a], [b], [a]])
    appr = FakeApprover(lambda: next(drafts), [Refused("gateway", "x", "y"), Approved(9)])
    asked = []

    def person(draft):
        asked.append(draft.shown_sha256)
        if draft.shown_sha256 == "cd" * 32:
            raise RuntimeError("the person closed the dialog")
        return hp.Decision(True, "person:owner")

    w = hp.ApprovalWatcher(appr, "sb", "/p/drawing-1", tmp_path / "a.jsonl", decide=person)
    assert w.poll_once() is None
    with pytest.raises(RuntimeError):
        w.poll_once()
    assert w.poll_once() == Approved(9)
    assert asked == ["ab" * 32, "cd" * 32, "ab" * 32]


def test_settle_wait_is_bounded_in_time(tmp_path, ledger):
    intake = FakeIntake(tmp_path)

    def card_turn():
        intake.store()
        return reply("CARD_READY")

    gw = LaggingGateway("never", ready_after=10**6)
    r = runner(tmp_path, ledger, FakeProfile(card_turn), intake, gateway=gw)
    r.log_poll, r.log_settle = 0.01, 0.2
    started = time.monotonic()
    r.make_card(job(), stamp="S1")
    assert time.monotonic() - started < 2.0


@pytest.mark.parametrize("kind", ["profile", "run", "gateway", "origin", "other", "cli"])
def test_private_failure_reason(tmp_path, ledger, kind):
    from services.broker.gateway import GatewayError
    from services.broker.openclaw_profile import ProfileError
    from services.broker.origin import OriginError

    error = {
        "profile": ProfileError,
        "run": hp.RunError,
        "gateway": GatewayError,
        "origin": OriginError,
        "other": OSError,
        "cli": subprocess.CalledProcessError,
    }[kind]

    def fail():
        if kind == "cli":
            raise error(1, ["private-command"], stderr="prefix" + "z" * 400)
        raise error("explanation")

    run = runner(tmp_path, ledger, FakeProfile(fail), FakeIntake(tmp_path))
    with pytest.raises(error):
        run.make_card(job(), stamp="failed")
    summary = json.loads((tmp_path / "attempts/failed-card-a-1/summary.json").read_text())
    reason = summary["errors"][0]
    if kind == "cli":
        assert reason == "CalledProcessError: exit 1: " + "z" * 400
    elif kind == "other":
        assert reason == "OSError"
    else:
        assert reason == f"{error.__name__}: explanation"


def test_failed_agent_exit_keeps_stderr_tail(tmp_path, ledger):
    profile = FakeProfile(lambda: done(rc=1, stderr="prefix" + "a" * 400))
    result = runner(tmp_path, ledger, profile, FakeIntake(tmp_path)).make_card(job())
    assert result.errors[0] == "ProfileError: agent failed (exit 1): " + "a" * 400
    assert len(profile.turns) == 2


def test_a_workspace_swapped_for_a_link_is_never_read(tmp_path, ledger, monkeypatch):
    # The link appears after any earlier check (modelled by is_symlink saying no): the
    # broker must open the workspace itself without following it, never by name twice.
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    fixture = Path(__file__).parents[2] / "sandbox/card-worker/tests/picture-state.json"
    (elsewhere / "say-uncheese-card-a-1.json").write_bytes(fixture.read_bytes())
    (tmp_path / "workspace").symlink_to(elsewhere, target_is_directory=True)
    monkeypatch.setattr(Path, "is_symlink", lambda self: False)

    r = runner(tmp_path, ledger, FakeProfile(lambda: reply("CUT")), FakeIntake(tmp_path))
    r.profile.dir = tmp_path
    r.counters = lambda _: {"helpers": {"helper-a": {"bytes_sent": 8}}}
    result = r.make_card(job())
    assert (result.picture_bytes_received, result.picture_bytes_declared) == (None, None)
    assert (elsewhere / "say-uncheese-card-a-1.json").exists()
