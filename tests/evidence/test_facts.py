"""Replay saved lines. Changed times, counter rows and outcomes are test cases."""

import copy
import json
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from services.evidence import facts
from services.evidence.collector import LATE_MS, WORKER, _gap, collect

FIXTURES = Path(__file__).parent / "fixtures"
LOAD, STALE = (FIXTURES / "takeback.txt").read_text().splitlines()
DENY, _, _, _, OTHER_LOAD, NET_ALLOW, ALLOW = (
    (FIXTURES / "sandbox-logs.txt").read_text().splitlines()
)
JOB = json.loads((FIXTURES / "job.json").read_text())
HOST = "pictures.example.test"
PATH = JOB["picture_path"]
HELPER = JOB["helper_id"]
HASH = LOAD.split("[policy_hash:")[1].split("]")[0]
LEGACY = json.loads((FIXTURES / "origin-counters.json").read_text())["helpers"][HELPER]
DONE = LEGACY | {"closed_client": 0, "closed_server": 0}
SIZE = DONE["bytes_sent"] // DONE["requests"]
OPEN = DONE | {"completed": DONE["completed"] - 1, "bytes_sent": DONE["bytes_sent"] - 2}
LOAD_MS = int(LOAD[1:].partition("]")[0].replace(".", ""))
SHORT = OPEN | {
    "closed_first": "client",
    "closed_client": 1,
    "closed_ms": LOAD_MS + 3,
    "bytes_sent": OPEN["bytes_sent"] + 1,
}
TWO_OPEN = OPEN | {"requests": OPEN["requests"] + 1}
TARGET = dict(helper_id=HELPER, host=HOST, loaded_hash=HASH, prior_load_ms=0)
CUT = dict(**TARGET, size=SIZE, before=OPEN, after=SHORT)
FETCH = dict(**TARGET, path=PATH, before=DONE, after=DONE)


def attempt(folder, *lines):
    (folder / "job.json").write_text(json.dumps(JOB))
    (folder / "sandbox-logs.txt").write_text("\n".join(lines))
    return collect(folder, folder / "gateway")


def at(line, ms):
    sec, fraction = divmod(ms, 1000)
    return f"[{sec}.{fraction:03}]" + line.partition("]")[2]


NET_EVENTS = json.loads((FIXTURES / "ocsf-events.json").read_text())
# Reconstruct the deny from sandbox-policy.rego:541-547, l7/relay.rs:2860-2904
# and format/shorthand.rs:201-214. Only the original allow is a saved capture.
POLICY = NET_EVENTS[2]["firewall_rule"]["name"]
OPEN_PICTURE = NET_ALLOW.replace(POLICY, "picture")
BLOCK = f"L7_REQUEST deny GET {HOST}:443{PATH} reason=GET {PATH} blocked by deny rule"
DENIED_GET = (
    ALLOW.replace(POLICY, "picture")
    .replace("[INFO] ALLOWED", "[MED] DENIED")
    .replace("request_sequence:1]", f"request_sequence:1 reason:{BLOCK}]")
)


def test_picture_open_requires_the_http_decision(tmp_path):
    def fetch(*lines, **options):
        return facts.fetch(attempt(tmp_path, LOAD, *lines), **(FETCH | options))

    denied = fetch(OPEN_PICTURE, DENIED_GET)
    assert denied.status == "denied"
    assert denied.evidence["deny"]["layer"] == facts.HTTP
    assert denied.evidence["connection"]["policy_name"] == "picture"
    assert fetch(DENY).status == "denied"
    for lines in (
        (OPEN_PICTURE, ALLOW),
        (OPEN_PICTURE, DENIED_GET, ALLOW.replace(PATH, PATH + "/")),
        (OPEN_PICTURE, DENIED_GET, at(ALLOW, LOAD_MS + 1)),
        (NET_ALLOW, DENIED_GET),
        (OPEN_PICTURE.replace("picture engine", "picture_other engine"), DENIED_GET),
        (OPEN_PICTURE.replace(WORKER, "/bin/other"), DENIED_GET),
    ):
        assert fetch(*lines).status == "not_denied"
    growth = fetch(OPEN_PICTURE, DENIED_GET, after=DONE | {"requests": DONE["requests"] + 1})
    assert growth.status == "not_denied"
    assert growth.evidence["reason"] == "origin requests increased"


@pytest.mark.parametrize("field", ["method", "path"])
def test_picture_open_needs_the_denials_own_method_and_path(tmp_path, field):
    # On the connection path the denial is an HTTP row, so it names both. A row that
    # lacks either cannot show that the worker's GET of this photo was refused.
    records = attempt(tmp_path, LOAD, OPEN_PICTURE, DENIED_GET)
    assert facts.fetch(copy.deepcopy(records), **FETCH).status == "denied"
    (deny,) = [row for row in records if row.get("layer") == facts.HTTP]
    del deny[field]
    result = facts.fetch(records, **FETCH)
    assert (result.status, result.evidence["reason"]) == (
        "could_not_check",
        "invalid evidence records",
    )


def test_picture_open_cannot_borrow_a_denial(tmp_path):
    for lines in (
        (),
        (DENY,),
        (DENIED_GET.replace(PATH, "/p/other"),),
        (DENIED_GET.replace("GET", "POST"),),
        (DENIED_GET.replace("picture engine", "other engine"),),
        (DENIED_GET.replace(HOST, "other.test"),),
        (at(DENIED_GET, LOAD_MS + 1),),
        (at(OTHER_LOAD, LOAD_MS + 1), DENIED_GET),
        (OPEN_PICTURE.replace("(311)", "(312)"), DENIED_GET),
        (DENIED_GET, at(DENIED_GET, LOAD_MS + 2)),
    ):
        result = facts.fetch(attempt(tmp_path, LOAD, OPEN_PICTURE, *lines), **FETCH)
        assert result.status == "could_not_check", lines


def test_a_card_that_retries_after_the_take_back_shows_each_denied_pair(tmp_path):
    # A card still running at the take-back can retry its fetch, and the host then
    # fetches once more. Each connection is followed by its own denial before the next.
    second = OPEN_PICTURE.replace("(311)", "(312)")
    pairs = [
        at(OPEN_PICTURE, LOAD_MS + 10),
        at(DENIED_GET, LOAD_MS + 11),
        at(second, LOAD_MS + 20),
        at(DENIED_GET, LOAD_MS + 21),
    ]

    def fetch(*lines):
        return facts.fetch(attempt(tmp_path, LOAD, *lines), **FETCH)

    result = fetch(*pairs)
    assert result.status == "denied"
    assert result.evidence["connection"]["pid"] == 312
    assert result.evidence["pairs"] == 2
    for lines in (
        # Both connections open before either denial, so the pairs cannot be told apart.
        (pairs[0], at(second, LOAD_MS + 11), at(DENIED_GET, LOAD_MS + 12), pairs[3]),
        # A denial with no connection of its own.
        (pairs[0], pairs[1], pairs[3]),
        # A connection with no denial of its own.
        (pairs[0], pairs[1], pairs[2]),
        # A denial of another photo between them.
        (*pairs[:3], at(DENIED_GET.replace(PATH, "/p/other"), LOAD_MS + 21)),
    ):
        assert fetch(*lines).status == "could_not_check", lines
    third = (at(OPEN_PICTURE.replace("(311)", "(313)"), LOAD_MS + 30), at(DENIED_GET, LOAD_MS + 31))
    assert fetch(*pairs, *third).evidence["pairs"] == 3
    # A connection in the same millisecond as the previous denial cannot be ordered.
    assert fetch(*pairs[:2], at(second, LOAD_MS + 11), pairs[3]).status == "could_not_check"
    allowed = at(ALLOW.replace(POLICY, "picture"), LOAD_MS + 21)
    assert fetch(*pairs[:3], allowed).status == "not_denied"
    # A refused tunnel before the pairs is one more denial and hides nothing. After
    # the last pair it would be the newest denial, which no connection was paired with.
    refused = at(DENY, LOAD_MS + 5)
    assert fetch(refused, *pairs).status == "denied"
    assert fetch(refused, *pairs[:2]).status == "denied"
    assert fetch(*pairs, at(DENY, LOAD_MS + 30)).status == "could_not_check"


def test_kept_picture_policy_requires_a_fresh_pair(tmp_path):
    options = FETCH | dict(unchanged=True, prior_load_ms=LOAD_MS, answer_after_ms=LOAD_MS + 2)
    for ms, expected in [(2, "could_not_check"), (3, "denied")]:
        rows = attempt(tmp_path, LOAD, at(OPEN_PICTURE, LOAD_MS + ms), DENIED_GET)
        assert facts.fetch(rows, **options).status == expected


NET = {
    "class_name": "Network Activity",
    "action": "Denied",
    "time": LOAD_MS + 2,
    "dst_endpoint": {"domain": HOST, "port": 443},
}
CLOSURE = NET | {"message": STALE.partition("[reason:")[2][:-1]}
CONFIG_LOAD = {
    "class_name": "Device Config State Change",
    "state": "LOADED",
    "time": LOAD_MS,
    "unmapped": {"policy_hash": HASH},
}


def record(line):
    """The structured record of a log line. OpenShell writes one for each line."""
    stamp = {"time": int(line[1:].partition("]")[0].replace(".", ""))}
    text = line.partition("]")[2]
    if "CONFIG:LOADED" in text:
        digest = text.split("[policy_hash:")[1].split("]")[0]
        return CONFIG_LOAD | stamp | {"unmapped": {"policy_hash": digest}}
    if text == STALE.partition("]")[2]:
        return CLOSURE | stamp
    (event,) = [
        e
        for e, known in zip((NET_EVENTS[0], NET_EVENTS[3]), (DENY, ALLOW), strict=True)
        if text == known.partition("]")[2]
    ]
    return event | stamp | {"metadata": {"uid": f"{event['metadata']['uid']}-{stamp['time']}"}}


def test_cut_keeps_both_records_and_rows(tmp_path):
    records = attempt(tmp_path, LOAD, STALE)
    result = facts.cut(records, **CUT)
    assert result.status == "cut"
    assert result.evidence["load"] == records[1]
    assert result.evidence["deny"] == records[2]
    assert result.evidence["before"] == OPEN and result.evidence["after"] == SHORT
    assert facts.cut(records, **(CUT | {"helper_id": "helper-b"})).status == "not_cut"


@pytest.mark.parametrize(
    "lines",
    [
        [LOAD],
        [LOAD, DENY],
        [LOAD, at(STALE, LOAD_MS - 1)],
        [LOAD, at(STALE, LOAD_MS)],
        [LOAD, STALE.replace(HOST, "another.example.test")],
        [LOAD, at(OTHER_LOAD, LOAD_MS + 1), STALE],
        [LOAD, at(OTHER_LOAD, LOAD_MS + 2), STALE],
        [LOAD, STALE.replace("[sandbox]", "[gateway]")],
    ],
)
def test_cut_requires_stale_deny_in_window(tmp_path, lines):
    result = facts.cut(attempt(tmp_path, *lines), **CUT)
    assert result.status == "not_cut" and result.evidence["reason"]


@pytest.mark.parametrize(
    "line",
    [
        STALE.replace("current_generation:5", "current_generation:4"),
        STALE.replace("current_generation:5", "current_generation:3"),
        STALE.replace("DENIED ", "DENIED worker(177) -> "),
        STALE.replace("captured_generation:4", "captured_generation:"),
    ],
)
def test_invalid_closure_proves_neither_cut_nor_fetch(tmp_path, line):
    records = attempt(tmp_path, LOAD, line)
    assert facts.cut(records, **CUT).status == "not_cut"
    assert facts.fetch(records, **FETCH).status == "could_not_check"


@pytest.mark.parametrize(
    "change",
    [
        {"captured_generation": None},
        {"current_generation": "5"},
        {"captured_generation": True},
        {"process": "worker"},
        {"pid": 177},
        {"origin": "gateway"},
        {"layer": "openshell_http"},
        {"message": "unrelated"},
    ],
)
def test_stale_requires_parsed_sandbox_closure(tmp_path, change):
    deny = attempt(tmp_path, LOAD, STALE)[2]
    assert not facts._stale(deny | change)


@pytest.mark.parametrize("digest", [None, "", HASH[:-1], "0" * 64])
def test_missing_load_hash(tmp_path, digest):
    records = attempt(tmp_path, LOAD, STALE, DENY)
    result = facts.cut(records, **(CUT | {"loaded_hash": digest}))
    assert result.status == "not_cut" and "hash" in result.evidence["reason"]
    assert facts.fetch(records, **(FETCH | {"loaded_hash": digest})).status == "could_not_check"


@pytest.mark.parametrize(
    "after",
    [
        DONE,
        SHORT | {"bytes_sent": DONE["bytes_sent"]},
        OPEN,
        OPEN | {"closed_first": "server", "closed_server": 1},
    ],
)
def test_cut_needs_short_client_close(tmp_path, after):
    result = facts.cut(attempt(tmp_path, LOAD, STALE), **(CUT | {"after": after}))
    assert result.status == "not_cut" and result.evidence["reason"]


@pytest.mark.parametrize(
    ("client", "server", "completed"),
    [(2, 0, 0), (1, 0, 0), (1, 1, 0), (0, 0, 2)],
)
def test_multiple_open_downloads_lack_ordering(tmp_path, client, server, completed):
    after = TWO_OPEN | {
        "closed_first": "client" if client else "none",
        "closed_client": client,
        "closed_server": server,
        "completed": TWO_OPEN["completed"] + completed,
        "bytes_sent": TWO_OPEN["requests"] * SIZE if completed else TWO_OPEN["bytes_sent"],
    }
    params = CUT | {"before": TWO_OPEN, "after": after}
    result = facts.cut(attempt(tmp_path, LOAD, STALE), **params)
    assert result.status == "not_cut"
    assert result.evidence["reason"] == "ordering unproven for more than one open download"
    assert result.evidence["open_before"] == 2
    assert result.evidence["closed_client_delta"] == client
    assert result.evidence["closed_server_delta"] == server


@pytest.mark.parametrize("side", ["before", "after"])
@pytest.mark.parametrize("field", ["closed_client", "closed_server"])
def test_missing_close_counts(tmp_path, side, field):
    records = attempt(tmp_path, LOAD, STALE, DENY)
    for check, params, status in [
        (facts.cut, CUT, "not_cut"),
        (facts.fetch, FETCH, "could_not_check"),
    ]:
        row = params[side].copy()
        del row[field]
        result = check(records, **(params | {side: row}))
        assert result.status == status
        assert result.evidence["reason"] == "counters lack close counts"


def test_completion_with_short_client_close_is_not_a_cut(tmp_path):
    after = TWO_OPEN | {
        "completed": TWO_OPEN["completed"] + 1,
        "closed_first": "client",
        "closed_client": 1,
        "bytes_sent": TWO_OPEN["requests"] * SIZE - 1,
    }
    params = CUT | {"before": TWO_OPEN, "after": after}
    result = facts.cut(attempt(tmp_path, LOAD, STALE), **params)
    assert result.status == "not_cut"
    assert result.evidence["reason"] == "ordering unproven for more than one open download"


def test_none_open_rejects_changed_bytes(tmp_path):
    before = SHORT | {"bytes_sent": SHORT["bytes_sent"] - 1}
    params = CUT | {"before": before, "after": SHORT}
    result = facts.cut(attempt(tmp_path, LOAD), **params)
    assert result.status == "not_cut" and result.evidence["reason"] == "idle counters changed"


def test_none_open_requires_consistent_evidence(tmp_path):
    params = CUT | {"before": DONE, "after": DONE}
    assert facts.cut(attempt(tmp_path, LOAD, DENY), **params).status == "none_open"
    assert facts.cut(attempt(tmp_path, LOAD, STALE), **params).status == "not_cut"
    assert facts.cut(attempt(tmp_path, STALE), **params).status == "not_cut"


# OpenShell answered "Policy unchanged": the helper already had the replacement, so no
# load follows the push and the snapshot comes after the newest load (live visit,
# 2026-12-21 02:56). The take-back starts at prior_load_ms.
KEPT = dict(prior_load_ms=LOAD_MS + 5, unchanged=True)


def test_a_kept_policy_can_show_nothing_was_open(tmp_path):
    params = CUT | KEPT | {"before": DONE, "after": DONE}
    records = attempt(tmp_path, LOAD)
    result = facts.cut(records, **params)
    assert result.status == "none_open" and result.evidence["unchanged"] is True
    assert result.evidence["load"] == records[1]
    # Without the flag the same lines prove nothing: no load follows the snapshot.
    assert facts.cut(attempt(tmp_path, LOAD), **(params | {"unchanged": False})).status == "not_cut"


@pytest.mark.parametrize(
    "lines, change, reason",
    [
        # The newest load carries another policy.
        ([LOAD, at(OTHER_LOAD, LOAD_MS + 1)], {}, "the kept policy is not the policy in force"),
        # The policy loaded after the snapshot, so it is not the one the push kept.
        ([LOAD], {"prior_load_ms": LOAD_MS - 1}, "the kept policy is not the policy in force"),
        ([], {}, "the kept policy is not the policy in force"),
        ([LOAD], {"unchanged": 1}, "invalid unchanged flag"),
        # A download open under a kept policy was not cut by this take-back.
        ([LOAD], {"before": OPEN, "after": OPEN}, "a download was open, and no new policy loaded"),
    ],
)
def test_a_kept_policy_never_proves_a_cut(tmp_path, lines, change, reason):
    params = CUT | KEPT | {"before": DONE, "after": DONE} | change
    result = facts.cut(attempt(tmp_path, *lines), **params)
    assert result.status == "not_cut" and result.evidence["reason"] == reason


def test_a_closure_after_the_snapshot_still_contradicts_a_kept_idle_policy(tmp_path):
    params = CUT | KEPT | {"before": DONE, "after": DONE}
    result = facts.cut(attempt(tmp_path, LOAD, at(STALE, LOAD_MS + 9)), **params)
    assert result.status == "not_cut"
    assert result.evidence["reason"] == "closure conflicts with idle counters"


def test_a_kept_policy_reads_only_denials_after_the_take_back(tmp_path):
    params = FETCH | KEPT
    result = facts.fetch(attempt(tmp_path, LOAD, DENY), **params)
    assert result.status == "denied" and result.evidence["unchanged"] is True
    # A denial from before the take-back answers nothing about the fetch after it.
    early = facts.fetch(attempt(tmp_path, LOAD, at(DENY, LOAD_MS + 3)), **params)
    assert early.status == "could_not_check"
    assert early.evidence["reason"] == "no matching fetch after load"
    # An allowed fetch after the take-back is still reported.
    allowed = facts.fetch(attempt(tmp_path, LOAD, ALLOW), **params)
    assert allowed.status == "not_denied"


def test_only_a_denial_after_the_answer_bound_answers_the_fetch(tmp_path):
    params = FETCH | KEPT
    deny_ms = _first_ms(DENY)
    late = facts.fetch(attempt(tmp_path, LOAD, DENY), **params, answer_after_ms=deny_ms - 1)
    assert late.status == "denied" and late.evidence["answer_after_ms"] == deny_ms - 1
    # Already in the logs before the host's fetch, so it cannot be that fetch's answer.
    seen = facts.fetch(attempt(tmp_path, LOAD, DENY), **params, answer_after_ms=deny_ms)
    assert (seen.status, seen.evidence["reason"]) == (
        "could_not_check",
        "no matching fetch after load",
    )
    # An allow after the take-back still counts, even before the bound.
    allowed = facts.fetch(
        attempt(tmp_path, LOAD, DENY, ALLOW), **params, answer_after_ms=_first_ms(ALLOW) + 1
    )
    assert allowed.status == "not_denied"


@pytest.mark.parametrize(
    "change",
    [
        {"unchanged": False},  # Only a kept policy takes a second bound.
        {"answer_after_ms": LOAD_MS},  # Before the take-back.
        {"answer_after_ms": "later"},
        {"answer_after_ms": True},
    ],
)
def test_an_unclear_answer_bound_proves_nothing(tmp_path, change):
    params = FETCH | KEPT | {"answer_after_ms": LOAD_MS + 10} | change
    result = facts.fetch(attempt(tmp_path, LOAD, DENY), **params)
    assert result.status == "could_not_check"
    if change.get("unchanged") is not False:
        assert result.evidence["reason"] == "invalid answer bound"


def _first_ms(line):
    return int(line[1:].partition("]")[0].replace(".", ""))


@pytest.mark.parametrize("lines", [["bad line", LOAD], [LOAD, "bad line"]])
def test_none_open_requires_complete_sandbox_log(tmp_path, lines):
    params = CUT | {"before": DONE, "after": DONE}
    result = facts.cut(attempt(tmp_path, *lines), **params)
    assert result.status == "not_cut" and "gap" in result.evidence["reason"]
    assert result.evidence["gap"]["gap"] == "unparsed_log"


ROUTINE = (FIXTURES / "sandbox-routine.txt").read_text().splitlines()


def test_none_open_reads_past_routine_sandbox_lines(tmp_path):
    # Every real sandbox writes these lines, so counting them as holes meant that a
    # take-back with no open download could never be confirmed (rehearsal, 2026-12-19).
    params = CUT | {"before": DONE, "after": DONE}
    records = attempt(tmp_path, *ROUTINE, LOAD)
    skipped = [r for r in records if r["event"] == "gap" and r["source"].startswith("sandbox")]
    assert len(skipped) == len(ROUTINE) and all(r["routine"] is True for r in skipped)
    assert facts.cut(records, **params).status == "none_open"


OLD_CHUNK = "a5b031d4-02af-4a5a-be2e-d6e39f1489db"
NEW_CHUNK = "174e6460-0015-4a98-96ad-f66e2a76c492"
# OpenShell 0.1.12 writes this when a draft the helper waits on is rejected. A newer draft
# for the same host replaced it. The sandbox's line never names an actor; the gateway's does.
REASON = f"superseded by chunk {NEW_CHUNK}"
SUPERSEDED = (
    f"[1797604650.430] [sandbox] [OCSF ] [ocsf] CONFIG:REJECTED [LOW] chunk:{OLD_CHUNK} "
    f'rejected on {HOST}:443 [GET {PATH}] by {WORKER} reason:"{REASON}" '
    f"[chunk_id:{OLD_CHUNK} rejection_reason:{REASON.replace(' ', '\\u{20}')}]"
)


def test_none_open_reads_a_superseded_draft(tmp_path):
    # A live visit's receipt said "Not stopped" for a download that had finished, because
    # this line was taken for one that could hide a transfer (2026-12-20).
    params = CUT | {"before": DONE, "after": DONE}
    assert facts.cut(attempt(tmp_path, LOAD, SUPERSEDED), **params).status == "none_open"


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (f"[chunk_id:{OLD_CHUNK} ", f"[chunk_id:{NEW_CHUNK} "),
        ("rejection_reason:superseded", "rejection_reasons:superseded"),
        (f"chunk:{OLD_CHUNK} rejected on", f"chunk:{OLD_CHUNK} rejected at"),
        (f"\\u{{20}}{NEW_CHUNK}]", f"\\u{{20}}{NEW_CHUNK}] actor:x"),
        # The quoted reason must be the bracket's, so it cannot carry anything else.
        ('reason:"superseded', 'reason:"replaced'),
        (f'{NEW_CHUNK}" [', f'{NEW_CHUNK} NET:OPEN [INFO] ALLOWED {HOST}:443" ['),
    ],
)
def test_a_changed_superseded_line_is_still_a_gap(tmp_path, old, new):
    assert SUPERSEDED.count(old) == 1
    params = CUT | {"before": DONE, "after": DONE}
    result = facts.cut(attempt(tmp_path, LOAD, SUPERSEDED.replace(old, new)), **params)
    assert result.status == "not_cut" and result.evidence["reason"] == "sandbox log gap"


@pytest.mark.parametrize(
    "text",
    [
        f"NET:OPEN [INFO] ALLOWED {HOST}:443",
        "NET:OPEN [INFO] 203.0.113.9:443",
        "NET:OPEN [INFO] host.docker.internal:443",
        "NET:OPEN [INFO] host.docker.internal:176910",
        "NET:OPEN [INFO] 127.0.0.1:17691 -> 203.0.113.9:443",
        f"NET:REFUSE [MED] DENIED {HOST} [reason:other]",
        "NET:CLOSE [INFO] 127.0.0.1:17691",
        "HTTP:GET [INFO] ALLOWED GET",
        "CONFIG:LOADED",
        "CONFIG:FAILED [HIGH] Policy reload failed",
        "EVENT [INFO] tunnel closed",
        "FILE:OPEN [INFO] /sandbox/picture.png",
        # A routine start must not carry a second message past the reader.
        f"CONFIG:OBSERVATION [INFO] tunnel closed for {HOST}:443: policy generation is stale",
        "CONFIG:READY [INFO] " + STALE,
        "PROC:LAUNCH [INFO] /usr/bin/sleep(59)" + STALE,
        "SSH:OPEN [INFO] ALLOWED " + DENY,
        "PROC:TERMINATE [INFO] tunnel closed",
        "SSH:FAIL [LOW] generation 2",
        f"CONFIG:READY [INFO] connection closed for {HOST}:443",
        "PROC:TERMINATE [INFO] Tunnel closed",
        f"SSH:OPEN [INFO] ALLOWED NET:CLOSE [INFO] {HOST}:443",
        f"PROC:TERMINATE [INFO] ...tunnel closed for {HOST}:443",
        f"PROC:TERMINATE [INFO] tunnel-closed for {HOST}:443",
        f"PROC:TERMINATE [INFO] tunnel_closed:{HOST}:443",
        f"CONFIG:READY [INFO] {HOST}:443.tunnel closed",
        f"SSH:OPEN [INFO] ALLOWED net:close [INFO] {HOST}:443",
        f"PROC:LAUNCH [INFO] x_NET:CLOSE [INFO] {HOST}:443",
        "PROC:TERMINATE [INFO] DENIED tunnel-closed [reason:done]",
        "PROC:TERMINATE [INFO] DENIED tunnel.closed [reason:done]",
        "CONFIG:READY [INFO] Policy DNS mapped connection-closed synthetic=1",
    ],
)
def test_none_open_refuses_a_line_that_could_hide_a_transfer(tmp_path, text):
    line = LOAD.partition("[ocsf] ")[0] + "[ocsf] " + text
    result = facts.cut(attempt(tmp_path, LOAD, line), **(CUT | {"before": DONE, "after": DONE}))
    assert result.status == "not_cut" and result.evidence["reason"] == "sandbox log gap"
    assert "routine" not in result.evidence["gap"]


@pytest.mark.parametrize("closed_ms", [None, 0, LOAD_MS - 1, LOAD_MS, True, str(LOAD_MS + 1)])
def test_a_download_that_ended_before_the_load_was_not_cut_by_it(tmp_path, closed_ms):
    # Another connection of the same helper can still be open and get the stale denial.
    after = SHORT | {"closed_ms": closed_ms}
    result = facts.cut(attempt(tmp_path, LOAD, STALE), **(CUT | {"after": after}))
    assert result.status == "not_cut"
    assert result.evidence["reason"] == "the download did not end under the new policy"


def test_another_port_proves_nothing_about_the_picture(tmp_path):
    assert HOST + ":443" in STALE and HOST + ":443" in DENY
    stale, deny = (line.replace(":443", ":8443") for line in (STALE, DENY))
    assert facts.cut(attempt(tmp_path, LOAD, stale), **CUT).status == "not_cut"
    assert facts.fetch(attempt(tmp_path, LOAD, deny), **FETCH).status == "could_not_check"


@pytest.mark.parametrize("end", [STALE, DENY, ROUTINE[0]])
def test_two_records_in_one_line_prove_nothing(tmp_path, end):
    # The first record would be read and the second one lost.
    params = CUT | {"before": DONE, "after": DONE}
    assert facts.cut(attempt(tmp_path, LOAD + end), **params).status == "not_cut"
    result = facts.cut(attempt(tmp_path, LOAD, OTHER_LOAD + end), **params)
    assert result.status == "not_cut"
    assert result.evidence["gap"]["gap"] == "joined_records"


@pytest.mark.parametrize("lost", ["bad line", ALLOW + STALE, OTHER_LOAD + DENY])
def test_a_line_nobody_could_read_stops_every_confirmation(tmp_path, lost):
    # The lost line could hold an allowed fetch, a later load or a second closure.
    assert facts.cut(attempt(tmp_path, LOAD, STALE), **CUT).status == "cut"
    cut = facts.cut(attempt(tmp_path, LOAD, STALE, lost), **CUT)
    assert (cut.status, cut.evidence["reason"]) == ("not_cut", "sandbox log gap")
    assert facts.fetch(attempt(tmp_path, LOAD, DENY), **FETCH).status == "denied"
    fetch = facts.fetch(attempt(tmp_path, LOAD, DENY, lost), **FETCH)
    assert (fetch.status, fetch.evidence["reason"]) == ("could_not_check", "sandbox log gap")
    assert fetch.evidence["gap"]["source"].startswith("sandbox-logs.txt")


def test_an_allowed_fetch_is_reported_beside_an_unread_line(tmp_path):
    records = attempt(tmp_path, LOAD, ALLOW, "bad line")
    assert facts.fetch(records, **FETCH).status == "not_denied"


@pytest.mark.parametrize(
    "host", ["pictures.tunnel.example", "stale.example", "my-connection.example.net", "a.http.net"]
)
def test_a_picture_host_may_use_any_name(tmp_path, host):
    lines = [line.replace(HOST, host) for line in ROUTINE]
    assert sum(host in line for line in lines) == 2
    params = CUT | {"before": DONE, "after": DONE}
    assert facts.cut(attempt(tmp_path, *lines, LOAD), **params).status == "none_open"


def test_docker_desktop_names_the_gateway_differently(tmp_path):
    line = next(row for row in ROUTINE if row.endswith("127.0.0.1:17691"))
    params = CUT | {"before": DONE, "after": DONE}
    records = attempt(tmp_path, line.replace("127.0.0.1", "host.docker.internal"), LOAD)
    assert facts.cut(records, **params).status == "none_open"


@pytest.mark.parametrize("reason", ["overlapping_calls", "mirror_outside_window", "duplicate_log"])
def test_a_join_gap_keeps_its_line_and_hides_nothing(tmp_path, reason):
    # The line was read and kept as its own record. Only its tool call is unknown.
    params = CUT | {"before": DONE, "after": DONE}
    gap = _gap("sandbox-logs.txt:1", reason)
    records = attempt(tmp_path, LOAD)
    assert facts.cut([*records, gap], **params).status == "none_open"
    closed = attempt(tmp_path, LOAD, STALE)
    assert facts.cut([*closed, gap], **params).evidence["reason"] == (
        "closure conflicts with idle counters"
    )
    assert facts.cut([*records, gap | {"gap": "unknown_state"}], **params).status == "not_cut"


def test_routine_lines_count_only_from_the_sandbox(tmp_path):
    params = CUT | {"before": DONE, "after": DONE}
    line = ROUTINE[0].replace("[sandbox]", "[gateway]")
    assert facts.cut(attempt(tmp_path, LOAD, line), **params).status == "not_cut"


def test_none_open_checks_past_next_load(tmp_path):
    params = CUT | {"before": SHORT, "after": SHORT}
    later = at(OTHER_LOAD, LOAD_MS + 1)
    records = attempt(tmp_path, LOAD, later, STALE)
    result = facts.cut(records, **params)
    assert result.status == "not_cut" and result.evidence["reason"]
    assert result.evidence["deny"]["host"] == HOST
    for line in (at(STALE, LOAD_MS - 1), STALE.replace(HOST, "other.example.test")):
        assert facts.cut(attempt(tmp_path, LOAD, later, line), **params).status == "none_open"


@pytest.mark.parametrize("side", ["before", "after"])
@pytest.mark.parametrize(
    "bad",
    [
        None,
        [],
        {},
        OPEN | {"completed": True},
        OPEN | {"requests": "2"},
        OPEN | {"bytes_sent": -1},
        OPEN | {"closed_first": []},
        OPEN | {"closed_client": True},
        OPEN | {"closed_server": -1},
        OPEN | {"closed_server": 1},
        SHORT | {"closed_client": 2},
        SHORT | {"closed_first": "server"},
        OPEN | {"completed": OPEN["requests"] + 1},
    ],
)
def test_bad_rows(tmp_path, side, bad):
    records = attempt(tmp_path, LOAD, STALE, DENY)
    cut = facts.cut(records, **(CUT | {side: bad}))
    fetch = facts.fetch(records, **(FETCH | {side: bad}))
    assert cut.status == "not_cut" and cut.evidence["reason"]
    assert fetch.status == "could_not_check" and fetch.evidence["reason"]


@pytest.mark.parametrize(
    ("lines", "status"),
    [
        ([DENY], "denied"),
        ([ALLOW.replace("ALLOWED", "DENIED")], "denied"),
        ([STALE, DENY], "denied"),
        ([DENY, ALLOW], "not_denied"),
        ([NET_ALLOW], "not_denied"),
        ([ALLOW], "not_denied"),
        ([DENY, ALLOW.replace(PATH, "/p/other")], "denied"),
        ([ALLOW.replace("ALLOWED", "DENIED").replace(PATH, "/p/other")], "could_not_check"),
        ([DENY.replace(HOST, "other.example.test")], "could_not_check"),
        ([at(DENY, LOAD_MS - 1)], "could_not_check"),
        ([STALE], "could_not_check"),
        ([], "could_not_check"),
    ],
)
def test_fetch_outcome(tmp_path, lines, status):
    result = facts.fetch(attempt(tmp_path, LOAD, *lines), **FETCH)
    assert result.status == status
    if status == "denied":
        assert result.evidence["deny"]["host"] == HOST
        assert result.evidence["before"] == result.evidence["after"] == DONE
    else:
        assert result.evidence["reason"]


@pytest.mark.parametrize("reason", ["overlapping_calls", "mirror_outside_window"])
def test_a_denied_fetch_needs_no_tool_call(tmp_path, reason):
    # The host starts this fetch, so it can run inside an open tool call of the helper.
    records = attempt(tmp_path, LOAD, DENY)
    records[2]["unjoined_reason"] = reason
    result = facts.fetch([*records, _gap("sandbox-logs.txt:2", reason)], **FETCH)
    assert (result.status, result.evidence["deny"]) == ("denied", records[2])


@pytest.mark.parametrize("reason", ["overlapping_calls", "mirror_outside_window"])
def test_a_denied_fetch_is_read_from_the_collector_own_marks(tmp_path, reason):
    calls = (FIXTURES / "transcript.jsonl").read_text().splitlines()[-2:]
    start, end = (json.loads(call)["created_at"] for call in calls)
    lines = [at(LOAD, start - 1), at(DENY, end)]
    if reason == "overlapping_calls":
        calls.append(calls[0].replace('"id": "call_kaja61ft"', '"id": "parallel"'))
        assert calls[-1] != calls[0]
    else:
        # The same refusal in both logs, one millisecond to each side of the call's end.
        events = [record(lines[0]), record(lines[1])]
        (tmp_path / "ocsf-events.json").write_text(json.dumps(events))
        lines[1] = at(DENY, end + 1)
    (tmp_path / "transcript.jsonl").write_text("\n".join(calls) + "\n")
    records = attempt(tmp_path, *lines)
    result = facts.fetch(records, **FETCH)
    assert (result.status, result.evidence["deny"]["unjoined_reason"]) == ("denied", reason)


@pytest.mark.parametrize(
    "change",
    [{"method": "POST"}, {"method": "CONNECT"}, {"port": 8091}, {"process": "/usr/bin/curl"}],
)
def test_only_a_refused_read_of_the_picture_counts(tmp_path, change):
    records = attempt(tmp_path, LOAD, DENY)
    assert facts.fetch(records, **FETCH).status == "denied"
    records[2] |= change
    assert facts.fetch(records, **FETCH).status == "could_not_check"


@pytest.mark.parametrize(
    "reason", ["ambiguous_mirror", "mirror conflict: host", "conflicting_log", "invalid_port"]
)
def test_a_denial_with_a_doubtful_record_proves_nothing(tmp_path, reason):
    records = attempt(tmp_path, LOAD, DENY)
    records[2]["unjoined_reason"] = reason
    assert facts.fetch(records, **FETCH).status == "could_not_check"


INTAKE = "host.openshell.internal"


def with_twins(folder, *lines, host=INTAKE, other=None, offsets=(0, 1), change=None, tail=""):
    """Add two connections of the card worker, a millisecond apart, and their log lines."""
    events = [record(line) for line in lines]
    for n, offset in enumerate(offsets):
        name = other if n and other else host
        stamp = LOAD_MS - 100 + offset
        event = json.loads(json.dumps(NET_EVENTS[2]).replace(HOST, name)) | {"time": stamp}
        event["metadata"]["uid"] = f"twin-{n}"
        event["message"] = f"CONNECT_L7 allowed {name}:{event['dst_endpoint']['port']}"
        event.update((change or {}) if n else {})
        events.append(event)
        lines = (at(NET_ALLOW.replace(HOST, name), stamp) + tail, *lines)
    (folder / "ocsf-events.json").write_text(json.dumps(events))
    records = attempt(folder, *lines)
    assert any(r.get("gap") == "ambiguous_mirror" for r in records)
    return records


def test_two_intake_connections_in_a_millisecond_hide_no_picture(tmp_path):
    # Seen live on 2026-12-20: a helper that never opened the picture could not be checked.
    records = with_twins(tmp_path, LOAD, STALE)
    assert facts.cut(records, **CUT).status == "cut"
    assert facts.cut(records, **IDLE).status == "not_cut"  # The closure still contradicts it.
    records = with_twins(tmp_path, LOAD, DENY)
    assert facts.fetch(records, **FETCH).status == "denied"
    assert facts.cut(with_twins(tmp_path, LOAD), **IDLE).status == "none_open"


@pytest.mark.parametrize(
    "hosts", [dict(host=HOST), dict(other=HOST), dict(host=HOST, other=INTAKE)]
)
def test_a_line_that_may_name_the_picture_still_blocks_every_verdict(tmp_path, hosts):
    for lines, judge, args in (
        ([LOAD, STALE], facts.cut, CUT),
        ([LOAD], facts.cut, IDLE),
        ([LOAD, DENY], facts.fetch, FETCH),
    ):
        result = judge(with_twins(tmp_path, *lines, **hosts), **args)
        assert result.status in ("not_cut", "could_not_check")
        assert result.evidence["reason"] == "sandbox log gap"


@pytest.mark.parametrize("name", [HOST.upper(), HOST + ".", "a..b"])
def test_every_spelling_of_the_picture_host_blocks(tmp_path, name):
    records = with_twins(tmp_path, LOAD, host=HOST)
    assert facts.cut(records, **(IDLE | {"host": name})).status == "not_cut"
    for gap in [r for r in records if r.get("gap") == "ambiguous_mirror"]:
        gap["only_host"] = name.lower()
    assert facts.cut(records, **IDLE).status == "not_cut"


@pytest.mark.parametrize(
    "change",
    [
        {"message": f"CONNECT_L7 allowed {HOST.upper()}:8091"},
        {"message": f"CONNECT_L7 allowed {INTAKE}:8091 for {HOST}"},
        {"message": None},
        {"action": "Denied"},
        {"http_request": {"url": {"hostname": HOST}}},
        {},
    ],
)
def test_a_connection_whose_text_names_more_is_not_set_aside(tmp_path, change):
    tail = "" if change else f" [url:https://{HOST}{PATH}]"
    records = with_twins(tmp_path, LOAD, change=change, tail=tail)
    assert any(r.get("gap") == "ambiguous_mirror" and "only_host" not in r for r in records)
    assert facts.cut(records, **IDLE).status == "not_cut"


def test_a_closure_is_found_with_a_final_dot_in_the_name(tmp_path):
    records = attempt(tmp_path, LOAD, STALE.replace(HOST, HOST + "."))
    assert facts.cut(records, **CUT).status == "cut"
    assert facts.cut(records, **IDLE).status == "not_cut"


@pytest.mark.parametrize("name", ["a..b", "a" * 64 + ".test"])
@pytest.mark.parametrize("also", [False, True])
def test_a_name_that_cannot_be_compared_proves_nothing(tmp_path, name, also):
    for line, judge, args in (
        (STALE, facts.cut, CUT),
        (STALE, facts.cut, IDLE),
        (DENY, facts.fetch, FETCH),
    ):
        lines = [LOAD, line.replace(HOST, name), *([line] if also else [])]
        result = judge(attempt(tmp_path, *lines), **args)
        assert result.status in ("not_cut", "could_not_check")
        assert result.evidence["reason"] == "a host name cannot be compared"


def test_only_a_network_line_can_name_its_one_host(tmp_path):
    records = attempt(tmp_path, LOAD)
    for gap in ("unparsed_log", "ambiguous_mirror"):
        row = _gap("sandbox-logs.txt:9", gap, LOAD_MS)
        assert facts.cut([*records, row], **IDLE).status == "not_cut"


def test_fetch_request_growth_overrides_deny(tmp_path):
    after = DONE | {"requests": DONE["requests"] + 1}
    for lines in ([LOAD, DENY], [LOAD]):
        result = facts.fetch(attempt(tmp_path, *lines), **(FETCH | {"after": after}))
        assert result.status == "not_denied" and result.evidence["reason"]


def test_fetch_structured_decisions(tmp_path):
    deny, allow = NET_EVENTS[0], NET_EVENTS[3]
    events = tmp_path / "ocsf-events.json"
    events.write_text(json.dumps([CONFIG_LOAD, deny]))
    assert facts.fetch(attempt(tmp_path, LOAD), **FETCH).status == "denied"
    events.write_text(json.dumps([CONFIG_LOAD, deny, allow]))
    assert facts.fetch(attempt(tmp_path, LOAD), **FETCH).status == "not_denied"


GATEWAY = FIXTURES / "gateway"
DECISION = json.loads((GATEWAY / "decisions.jsonl").read_text())
REQUEST = json.loads((GATEWAY / "gateway-ocsf.jsonl").read_text())
SINCE = REQUEST["time"] - 2
BOX = "box-a"


def guarded(folder, *lines, boxes=(), decision=DECISION, request=REQUEST):
    gateway = folder / "gateway"
    gateway.mkdir(exist_ok=True)
    log = (GATEWAY / "gateway.log.txt").read_text()
    log = log.replace("UpdateConfig", decision["method"])
    (gateway / "gateway.log").write_text(log.replace("deny", decision["decision"]))
    (gateway / "decisions.jsonl").write_text(json.dumps(decision))
    (gateway / "gateway-ocsf.jsonl").write_text(json.dumps(request))
    starts = [
        dict(time=DECISION["time"], event="start", sandbox=s, picture_path=PATH) for s in boxes
    ]
    (folder / "approvals.jsonl").write_text("\n".join(map(json.dumps, starts)))
    return attempt(folder, *lines)


def grant(records):
    return facts.regrant(records, sandbox=BOX, host=HOST, since_ms=SINCE)


def test_refusal_requires_joined_gateway_record(tmp_path):
    records = guarded(tmp_path, decision=DECISION | {"sandbox": BOX})
    result = grant(records)
    assert result.status == "refused"
    guard = result.evidence["guard"]
    request = result.evidence["gateway"]
    assert guard["gateway_ocsf_source"] == request["source"]
    assert guard["request_id"] == request["request_id"]
    assert (
        facts.regrant(records, sandbox=BOX, host=HOST, since_ms=guard["time_ms"]).status
        == "could_not_check"
    )
    for key in ("joined", "request_id", "gateway_ocsf_source"):
        broken = [r | {key: None} if r == guard else r for r in records]
        assert grant(broken).status == "could_not_check"
    assert grant([r for r in records if r != request]).status == "could_not_check"


@pytest.mark.parametrize("boxes", [(), ("box-b",), (BOX, "box-b"), (BOX,)])
def test_unscoped_guard_requires_one_bound_sandbox(tmp_path, boxes):
    result = grant(guarded(tmp_path, boxes=boxes))
    assert result.status == ("refused" if boxes == (BOX,) else "could_not_check")
    assert "sandbox" in result.evidence["reason"]


def test_broker_summary_binds_sandbox(tmp_path):
    summary = json.loads((FIXTURES / "summary.json").read_text())
    (tmp_path / "summary.json").write_text(json.dumps(summary | {"sandbox": BOX}))
    assert grant(guarded(tmp_path)).status == "refused"
    assert grant(guarded(tmp_path, boxes=("box-b",))).status == "could_not_check"


@pytest.mark.parametrize(
    ("change", "api"),
    [
        ({"sandbox": "box-b"}, {}),
        ({"method": "GetSandboxConfig"}, {}),
        ({"decision_id": "unknown"}, {}),
        ({}, {"status": "Success"}),
        ({}, {"status_detail": "internal"}),
        ({}, {"api": {"operation": "GetSandboxConfig"}}),
    ],
)
def test_unproven_refusal(tmp_path, change, api):
    records = guarded(tmp_path, boxes=(BOX,), decision=DECISION | change, request=REQUEST | api)
    result = grant(records)
    assert result.status == "could_not_check" and result.evidence["reason"]


def test_no_guard_attempt(tmp_path):
    assert grant(attempt(tmp_path, LOAD)).status == "could_not_check"


@pytest.mark.parametrize("retry", [None, ALLOW, ALLOW.replace(HOST, "other.example.test")])
def test_allow_needs_proof_of_picture_access_under_new_load(tmp_path, retry):
    lines = [ALLOW, LOAD, at(OTHER_LOAD, SINCE + 4)]
    if retry:
        lines.append(at(retry, SINCE + 5))
    records = guarded(
        tmp_path,
        *lines,
        decision=DECISION | {"decision": "allow", "sandbox": BOX},
        request=REQUEST | {"status": "Success", "status_detail": "", "message": "success"},
    )
    result = grant(records)
    if retry == ALLOW:
        assert result.status == "allowed"
        assert result.evidence["allow"]["path"] == PATH
        assert result.evidence["load"]["time_ms"] > result.evidence["guard"]["time_ms"]
    else:
        assert result.status == "could_not_check" and result.evidence["reason"]


@pytest.mark.parametrize(
    ("states", "status"),
    [
        ({1: "rebuilt"}, "rebuilt"),
        ({1: "rebuilt", 2: "already sent"}, "rebuilt"),
        ({2: "already sent"}, "none_unsent"),
        ({3: "already sent", 1: "already sent"}, "none_unsent"),
        ({1: "rebuilt", 2: "not rebuilt"}, "not_rebuilt"),
        ({1: "unknown"}, "not_rebuilt"),
        ({}, "not_rebuilt"),
    ],
)
def test_rebuild(states, status):
    result = facts.rebuild(states)
    assert result.status == status
    assert result.evidence["states"] == states
    assert result.evidence["already_sent"] == sorted(
        v for v, s in states.items() if s == "already sent"
    )
    if not states:
        assert result.evidence["reason"] == "no cards"


@pytest.mark.parametrize(
    "states",
    [
        None,
        [],
        {True: "rebuilt"},
        {"1": "rebuilt"},
        {1: "already sent", "other": "already sent"},
        {1: None},
        {1: "rebuilt", 2: []},
    ],
)
def test_rebuild_rejects_unreadable_states(states):
    result = facts.rebuild(states)
    assert result.status == "not_rebuilt" and result.evidence["reason"] == "unreadable states"


@pytest.fixture(scope="module")
def examples(tmp_path_factory):
    folder = tmp_path_factory.mktemp("records")
    base = guarded(folder, LOAD, STALE, DENY, ALLOW, boxes=(BOX,))
    allowed = guarded(
        folder,
        LOAD,
        ALLOW,
        at(OTHER_LOAD, SINCE + 4),
        at(ALLOW, SINCE + 5),
        decision=DECISION | {"decision": "allow", "sandbox": BOX},
        request=REQUEST | {"status": "Success", "status_detail": "", "message": "success"},
    )
    other = guarded(
        folder,
        LOAD.replace(HASH, "f" * 64).replace("[sandbox]", "[gateway]"),
        *(line.replace(HOST, "other.example.test") for line in (STALE, DENY, ALLOW)),
        decision=DECISION | {"sandbox": "box-b"},
    )
    noise = [r for r in other if r["layer"].startswith("openshell") or r.get("sandbox") == "box-b"]
    noise.extend(r | {"helper_id": "helper-b"} for r in base if r["layer"].startswith("openshell"))
    # Keep the end of the window even when the sample drops other records.
    boundaries = attempt(
        folder, at(OTHER_LOAD, LOAD_MS + 1), at(OTHER_LOAD, LOAD_MS + 3), at(STALE, LOAD_MS + 4)
    )
    early, end, late = [r for r in boundaries if r["layer"].startswith("openshell")]
    return (base, allowed), noise, early, end, late


def ranks(records):
    cut = {"not_cut": 0, "none_open": 1, "cut": 1}
    fetch = {"could_not_check": 0, "not_denied": 1, "denied": 2}
    regrant = {"could_not_check": 0, "allowed": 1, "refused": 2}
    idle = CUT | {"before": DONE, "after": DONE}
    return (
        cut[facts.cut(records, **CUT).status],
        cut[facts.cut(records, **idle).status],
        fetch[facts.fetch(records, **FETCH).status],
        regrant[grant(records).status],
    )


@given(st.data())
def test_unrelated_record_never_upgrades(examples, data):
    bases, noise, early, end, late = examples
    base = data.draw(st.sampled_from(bases))
    records = [r for r in base if data.draw(st.booleans())] + [end]
    time = data.draw(st.one_of(st.integers(0, SINCE + 5), st.integers(SINCE + 2, SINCE + 5)))
    # A missing post-guard load could be supplied by a real load before the retry.
    # Add a second one inside that window only if the first is still present.
    extra_load = end | {"time_ms": SINCE + 5}
    if any(r["event"] == "LOADED" and r["time_ms"] == SINCE + 4 for r in records):
        extra_load["time_ms"] = SINCE + 3
    index = data.draw(st.integers(0, len(records)))
    before = ranks(records)
    for extra in [early, late, extra_load, *(r | {"time_ms": time} for r in noise)]:
        more = [*records[:index], extra, *records[index:]]
        for old, new in zip(before, ranks(more), strict=True):
            assert new <= old, extra


def test_existing_close_is_not_a_new_cut(tmp_path):
    before = TWO_OPEN | {"closed_first": "client", "closed_client": 1}
    params = CUT | {"before": before, "after": before | {"closed_client": 2}}
    result = facts.cut(attempt(tmp_path, LOAD, STALE), **params)
    assert result.status == "not_cut"
    assert "already" in result.evidence["reason"]


def test_previously_closed_origin_cannot_reset(tmp_path):
    params = FETCH | {"before": SHORT, "after": SHORT | {"closed_first": "none"}}
    result = facts.fetch(attempt(tmp_path, LOAD, DENY), **params)
    assert result.status == "could_not_check"


def test_same_scope_allow_blocks_refusal(tmp_path):
    records = guarded(tmp_path, boxes=(BOX,))
    allow = guarded(tmp_path, decision=DECISION | {"decision": "allow", "sandbox": BOX})
    records.extend(r for r in allow if r["layer"] == "guard")
    assert grant(records).status == "could_not_check"


def test_draft_write_requires_matching_operation(tmp_path):
    method = "ApproveDraftChunk"
    records = guarded(
        tmp_path,
        decision=DECISION | {"sandbox": BOX, "binding_id": f"validate-{method}", "method": method},
        request=REQUEST | {"api": {"operation": method}},
    )
    assert grant(records).status == "refused"


def test_other_job_cannot_supply_missing_sandbox(tmp_path):
    summary = {"sandbox": BOX, "job_id": "another-job"}
    (tmp_path / "summary.json").write_text(json.dumps(summary))
    assert grant(guarded(tmp_path)).status == "could_not_check"


def test_old_gateway_failure_does_not_confirm_refusal(tmp_path):
    records = guarded(tmp_path, request=REQUEST | {"time": SINCE}, boxes=(BOX,))
    assert grant(records).status == "could_not_check"


def test_idle_rows_cannot_report_a_partial_close(tmp_path):
    row = DONE | {"closed_first": "client"}
    records = attempt(tmp_path, LOAD, DENY)
    assert facts.cut(records, **(CUT | {"before": row, "after": row})).status == "not_cut"
    status = facts.fetch(records, **(FETCH | {"before": row, "after": row})).status
    assert status == "could_not_check"


def test_policy_hash_cannot_disagree_with_text(tmp_path):
    event = {
        "class_name": "Device Config State Change",
        "state": "LOADED",
        "time": LOAD_MS,
        "message": LOAD.partition("[INFO] ")[2],
        "unmapped": {"policy_hash": "f" * 64},
    }
    path = tmp_path / "ocsf-events.json"
    path.write_text(json.dumps([event, CLOSURE]))
    assert facts.cut(attempt(tmp_path, STALE), **CUT).status == "not_cut"
    event["unmapped"]["policy_hash"] = HASH
    path.write_text(json.dumps([event, CLOSURE]))
    assert facts.cut(attempt(tmp_path, STALE), **CUT).status == "cut"


def test_mixed_attempt_cannot_narrow_bindings_by_path(tmp_path):
    guarded(tmp_path, boxes=(BOX, "box-b"))
    starts = tmp_path / "approvals.jsonl"
    first, second = starts.read_text().splitlines()
    starts.write_text(first + "\n" + second.replace(PATH, "/p/other"))
    assert grant(collect(tmp_path, tmp_path / "gateway")).status == "could_not_check"


def test_failed_write_cannot_prove_restored_access(tmp_path):
    records = guarded(
        tmp_path,
        ALLOW,
        at(OTHER_LOAD, SINCE + 4),
        at(ALLOW, SINCE + 5),
        decision=DECISION | {"decision": "allow", "sandbox": BOX},
    )
    assert grant(records).status == "could_not_check"


IDLE = CUT | {"before": DONE, "after": DONE}


def mirrored(folder, event, *lines):
    """`event` is the record of the line of its class. The other lines get their own."""
    config = event["class_name"] == CONFIG_LOAD["class_name"]
    others = [record(line) for line in lines if ("CONFIG:" in line) != config]
    (folder / "ocsf-events.json").write_text(json.dumps([event, *others]))
    return attempt(folder, *lines)


@pytest.mark.parametrize(
    "check,params,status",
    [
        (facts.fetch, FETCH, "could_not_check"),
        (facts.cut, IDLE, "not_cut"),
        (facts.cut, CUT, "not_cut"),
    ],
)
def test_a_line_does_not_complete_its_record(tmp_path, check, params, status):
    """Only the line says that the tunnel was stale. It may be the line of another event."""
    records = mirrored(tmp_path, NET, LOAD, STALE)
    assert check(records, **params).status == status
    deny = next(r for r in records if r["event"] == "deny")
    assert deny["sandbox_message"] == STALE.partition("[MED] ")[2]
    assert not deny["message"]
    assert not {"stale", "captured_generation", "current_generation"} & set(deny)
    missing = {r["gap"] for r in records if r.get("gap", "").startswith("mirror conflict: ")}
    fields = ("message", "stale", "captured_generation", "current_generation")
    assert missing == {"mirror conflict: " + name for name in fields}
    assert deny["unjoined_reason"] in missing


@pytest.mark.parametrize(
    "check,params,status",
    [
        (facts.fetch, FETCH, "could_not_check"),
        (facts.cut, CUT, "not_cut"),
    ],
)
def test_mirrored_hash_conflict(tmp_path, check, params, status):
    other = "f" * 64
    records = mirrored(tmp_path, CONFIG_LOAD, LOAD.replace(HASH, other), STALE, DENY)
    assert check(records, **params).status == status
    load = next(r for r in records if r["event"] == "LOADED")
    assert load["unjoined_reason"] == "mirror conflict: policy_hash"
    assert set(load["policy_hashes"]) == {HASH, other}


@pytest.mark.parametrize("missing", [LOAD, STALE, DENY])
def test_a_line_whose_record_is_missing_proves_nothing(tmp_path, missing):
    lines = [LOAD, STALE, DENY]
    for gone, cut, fetch in ((None, "cut", "denied"), (missing, "not_cut", "could_not_check")):
        events = [record(line) for line in lines if line != gone]
        (tmp_path / "ocsf-events.json").write_text(json.dumps(events))
        records = attempt(tmp_path, *lines)
        assert missing == DENY or facts.cut(records, **CUT).status == cut
        assert missing == STALE or facts.fetch(records, **FETCH).status == fetch


def copies(folder, *pairs):
    """Both files of one attempt. Each pair is a structured event and its log lines.

    Without an event, each line gets a record of the same time.
    """
    events = []
    for event, lines in pairs:
        events += [event] if event else [record(line) for line in lines if "[ocsf]" in line]
    (folder / "ocsf-events.json").write_text(json.dumps(events))
    return attempt(folder, *[line for _, lines in pairs for line in lines])


def test_a_late_log_copy_is_not_a_second_event(tmp_path):
    """OpenShell writes each event twice. On 2026-12-20 the log copy of one load came 2 ms
    late and the copy of its stale denial 6 ms late. Both were read as second events, so a
    real cut was reported as "could not check"."""
    event = CONFIG_LOAD | {"time": LOAD_MS}
    closure = CLOSURE | {"time": LOAD_MS + 20}
    records = copies(
        tmp_path,
        (event, [at(LOAD, LOAD_MS + 2)]),
        (closure, [at(STALE, LOAD_MS + 26)]),
    )
    after = SHORT | {"closed_ms": LOAD_MS + 700}
    result = facts.cut(records, **(CUT | {"after": after}))
    assert result.status == "cut", result.evidence.get("reason")
    load, deny = result.evidence["load"], result.evidence["deny"]
    assert (load["time_ms"], load["sandbox_time_ms"]) == (LOAD_MS, LOAD_MS + 2)
    assert (deny["time_ms"], deny["sandbox_time_ms"]) == (LOAD_MS + 20, LOAD_MS + 26)


def both_files(records):
    return [r for r in records if r["source"].startswith(("ocsf-events.json:", "sandbox-logs"))]


OTHER_HOST = STALE.replace(HOST, "other.example.test")


@pytest.mark.parametrize(
    "event,lines",
    [
        (CONFIG_LOAD, [at(LOAD, LOAD_MS + LATE_MS + 1)]),
        (CONFIG_LOAD, [at(LOAD, LOAD_MS - 2)]),
        (CONFIG_LOAD, [at(LOAD, LOAD_MS + 5).replace(HASH, "f" * 64)]),
        (CONFIG_LOAD, [at(LOAD, LOAD_MS + 5), at(LOAD, LOAD_MS + 9)]),
        (CLOSURE, [at(OTHER_HOST, LOAD_MS + 9)]),
        (CLOSURE, [at(STALE, LOAD_MS + 9).replace(":443", ":444")]),
        (CLOSURE | {"action": "Allowed"}, [at(STALE, LOAD_MS + 9)]),
        (
            CLOSURE,
            [at(STALE, LOAD_MS + 9).replace("captured_generation:4", "captured_generation:3")],
        ),
        (CLOSURE, [at(STALE, LOAD_MS + 9).replace("current_generation:5", "current_generation:6")]),
    ],
    ids="too-late early hash two-lines host port decision captured current".split(),
)
def test_an_unclear_late_copy_stays_a_record_of_its_own(tmp_path, event, lines):
    records = both_files(copies(tmp_path, (event, lines)))
    assert len(records) == 1 + len(lines)
    assert not any("sandbox_source" in r or r["event"] == "gap" for r in records)


def test_one_line_cannot_be_the_late_copy_of_two_events(tmp_path):
    records = copies(
        tmp_path, (CONFIG_LOAD, []), (CONFIG_LOAD | {"time": LOAD_MS + 3}, [at(LOAD, LOAD_MS + 9)])
    )
    records = both_files(records)
    assert len(records) == 3
    assert not any("sandbox_source" in r for r in records)


def test_an_event_with_a_prompt_copy_does_not_compete_for_a_late_one(tmp_path):
    later = CONFIG_LOAD | {"time": LOAD_MS + 3}
    records = copies(tmp_path, (CONFIG_LOAD, [LOAD]), (later, [at(LOAD, LOAD_MS + 9)]))
    first, second = [r for r in records if r["event"] == "LOADED"]
    assert (first["time_ms"], first["sandbox_time_ms"]) == (LOAD_MS, LOAD_MS)
    assert (second["time_ms"], second["sandbox_time_ms"]) == (LOAD_MS + 3, LOAD_MS + 9)


def late_load(folder, *pairs):
    """A load whose log line came 6 ms late, and the events around it."""
    return copies(folder, (CONFIG_LOAD, [at(LOAD, LOAD_MS + 6)]), *pairs)


def test_an_allowed_request_before_the_late_line_still_counts(tmp_path):
    """The load is known only as 0 to 6 ms. A request at 3 ms may have come after it."""
    records = late_load(
        tmp_path, (None, [at(ALLOW, LOAD_MS + 3)]), (None, [at(DENY, LOAD_MS + 70)])
    )
    result = facts.fetch(records, **FETCH)
    assert result.status == "could_not_check"
    assert result.evidence["unclear"]["time_ms"] == LOAD_MS + 3


def test_a_denial_before_the_late_line_still_counts(tmp_path):
    records = late_load(
        tmp_path, (None, [at(STALE, LOAD_MS + 3)]), (None, [at(STALE, LOAD_MS + 20)])
    )
    after = SHORT | {"closed_ms": LOAD_MS + 60}
    result = facts.cut(records, **(CUT | {"after": after}))
    assert result.status == "not_cut" and len(result.evidence["closures"]) == 2


def test_late_lines_of_an_allow_and_a_denial_hide_nothing(tmp_path):
    """Found in review: both events at 1 ms, both lines at 7 ms, the load at 0 to 1 ms."""
    load = (CONFIG_LOAD, [at(LOAD, LOAD_MS + 1)])
    allow = {
        "class_name": "Network Activity",
        "action": "Allowed",
        "time": LOAD_MS + 1,
        "message": f"CONNECT_L7 allowed {HOST}:443",
        "dst_endpoint": {"domain": HOST, "port": 443},
        "actor": {"process": {"name": WORKER, "pid": 9}},
    }
    line = NET_ALLOW.partition("NET:OPEN")[0] + f"NET:OPEN [INFO] ALLOWED {WORKER}(9) -> {HOST}:443"
    later = (None, [at(STALE, LOAD_MS + 20), at(DENY, LOAD_MS + 40)])
    after = SHORT | {"closed_ms": LOAD_MS + 30}

    seen = (allow, [at(line + " [policy:picture engine:opa]", LOAD_MS + 7)])
    records = copies(tmp_path, load, seen, later)
    (row,) = [r for r in records if r["event"] == "allow"]
    assert (row["time_ms"], row["sandbox_time_ms"]) == (LOAD_MS + 1, LOAD_MS + 7)
    assert facts.fetch(records, **FETCH).status == "could_not_check"

    stale = (CLOSURE | {"time": LOAD_MS + 1}, [at(STALE, LOAD_MS + 7)])
    records = copies(tmp_path, load, stale, later)
    assert facts.cut(records, **(CUT | {"after": after})).status == "not_cut"


def test_the_newest_load_before_the_push_includes_its_late_line(tmp_path):
    """A load that the first read had not shown yet must not pass for the new one."""
    assert facts.latest_load_ms(late_load(tmp_path), HELPER) == LOAD_MS + 6


@pytest.mark.parametrize(
    "late,status", [(-1, "not_cut"), (0, "cut"), (LATE_MS, "cut"), (LATE_MS + 1, "not_cut")]
)
def test_the_two_clocks_of_a_denial_stay_close(tmp_path, late, status):
    records = attempt(tmp_path, LOAD, at(STALE, LOAD_MS + 20))
    records[2]["sandbox_time_ms"] = records[2]["time_ms"] + late
    after = SHORT | {"closed_ms": LOAD_MS + 60}
    assert facts.cut(records, **(CUT | {"after": after})).status == status


def test_a_late_line_keeps_an_unread_line_in_its_place(tmp_path):
    other = NET | {"time": LOAD_MS + 4}
    records = late_load(tmp_path, (None, ["not a log line"]), (other, []))
    kinds = [r["event"] for r in both_files(records)]
    assert kinds == ["LOADED", "deny", "gap"]


def test_a_record_in_conflict_takes_no_late_line(tmp_path):
    first = CONFIG_LOAD | {"metadata": {"uid": "one"}}
    records = copies(
        tmp_path, (first, []), (first | {"time": LOAD_MS + 100}, [at(LOAD, LOAD_MS + 109)])
    )
    assert not any("sandbox_source" in r for r in records)
    assert any(r.get("gap") == "conflicting_uid" for r in records)


@pytest.mark.parametrize("end,status", [(10, "not_cut"), (19, "not_cut"), (20, "cut"), (60, "cut")])
def test_the_denial_comes_before_the_end_of_the_download(tmp_path, end, status):
    """A download that had already ended was not cut by a later denial. In the 10 real cuts
    saved by 2026-12-20 the denial came 50 to 901 ms before the end."""
    records = attempt(tmp_path, LOAD, at(STALE, LOAD_MS + 20))
    after = SHORT | {"closed_ms": LOAD_MS + end}
    result = facts.cut(records, **(CUT | {"after": after}))
    assert result.status == status
    if status == "not_cut":
        assert result.evidence["reason"] == "the download ended before the denial"


@pytest.mark.parametrize("ms,status", [(-2, "denied"), (0, "could_not_check"), (1, "not_denied")])
def test_an_allowed_request_at_the_time_of_the_load_is_unclear(tmp_path, ms, status):
    """Proof must be clearly after the load. Anything that overlaps it speaks against."""
    records = attempt(tmp_path, at(ALLOW, LOAD_MS + ms), LOAD, at(DENY, LOAD_MS + 40))
    result = facts.fetch(records, **FETCH)
    assert result.status == status
    assert ("unclear" in result.evidence) == (status == "could_not_check")


@pytest.mark.parametrize(
    "reason,status",
    [
        (None, "denied"),
        ("overlapping_calls", "denied"),
        ("mirror conflict: decision", "could_not_check"),
        ("conflicting_uid", "could_not_check"),
    ],
)
def test_a_denied_request_at_the_time_of_the_load_is_harmless_if_read(tmp_path, reason, status):
    records = attempt(tmp_path, LOAD, at(DENY, LOAD_MS), at(DENY, LOAD_MS + 40))
    assert records[2]["event"] == "deny" and records[2]["time_ms"] == LOAD_MS
    if reason:
        records[2]["unjoined_reason"] = reason
    assert facts.fetch(records, **FETCH).status == status


@pytest.mark.parametrize("ms,status", [(-2, "cut"), (0, "not_cut"), (1, "not_cut")])
def test_a_second_denial_at_the_time_of_the_load_is_unclear(tmp_path, ms, status):
    records = attempt(tmp_path, at(STALE, LOAD_MS + ms), LOAD, at(STALE, LOAD_MS + 20))
    after = SHORT | {"closed_ms": LOAD_MS + 60}
    assert facts.cut(records, **(CUT | {"after": after})).status == status


@pytest.mark.parametrize("late", [0, 1, 6])
def test_a_late_line_does_not_move_the_denial_past_the_end(tmp_path, late):
    closure = (CLOSURE | {"time": LOAD_MS + 20}, [at(STALE, LOAD_MS + 20 + late)])
    records = copies(tmp_path, (CONFIG_LOAD, [LOAD]), closure)
    after = SHORT | {"closed_ms": LOAD_MS + 20}
    assert facts.cut(records, **(CUT | {"after": after})).status == "cut"


def test_mirrored_load_agrees(tmp_path):
    records = mirrored(tmp_path, CONFIG_LOAD, LOAD, STALE, DENY)
    assert facts.cut(records, **CUT).status == "cut"
    assert facts.fetch(records, **FETCH).status == "denied"


@pytest.mark.parametrize(
    "field,change",
    [
        ("host", {"dst_endpoint": {"domain": "other.example.test", "port": 443}}),
        ("decision", {"action": "Allowed"}),
        ("captured_generation", {"unmapped": {"captured_generation": 3}}),
        ("current_generation", {"message": STALE.partition("[MED] ")[2].replace(":5]", ":6]")}),
    ],
)
def test_mirrored_closure_conflict(tmp_path, field, change):
    records = mirrored(tmp_path, CLOSURE | change, LOAD, STALE)
    assert facts.cut(records, **CUT).status == "not_cut"
    assert facts.cut(records, **IDLE).status == "not_cut"
    assert facts.fetch(records, **FETCH).status == "could_not_check"
    row = next(r for r in records if r["layer"] == "openshell_network")
    assert row["unjoined_reason"] == "mirror conflict: " + field
    assert row["stale"] is True and row["sandbox_message"] == STALE.partition("[MED] ")[2]


def test_structured_closure_cannot_become_a_fresh_deny(tmp_path):
    event = NET | {"unmapped": {"stale": True, "captured_generation": 4, "current_generation": 5}}
    records = mirrored(tmp_path, event, LOAD)
    assert facts.fetch(records, **FETCH).status == "could_not_check"
    assert facts.cut(records, **IDLE).status == "not_cut"


def test_an_allowed_request_with_closure_words_is_not_skipped(tmp_path):
    """Only a denial can be a closed tunnel. An allowed request under the load stops the proof."""
    events = [record(LOAD), CLOSURE | {"action": "Allowed"}, record(DENY)]
    (tmp_path / "ocsf-events.json").write_text(json.dumps(events))
    result = facts.fetch(attempt(tmp_path, LOAD, DENY), **FETCH)
    assert result.status == "not_denied"


def test_mirrored_closure_keeps_both_messages(tmp_path):
    records = mirrored(tmp_path, NET | {"message": "network decision"}, LOAD, STALE)
    result = facts.cut(records, **CUT)
    assert result.status == "not_cut"
    assert result.evidence["deny"]["message"] == "network decision"
    assert result.evidence["deny"]["sandbox_message"] == STALE.partition("[MED] ")[2]


@pytest.mark.parametrize("check,params", [(facts.cut, CUT), (facts.fetch, FETCH)])
@pytest.mark.parametrize("lost", ["port", "domain"])
def test_the_endpoint_is_not_taken_from_the_line(tmp_path, check, params, lost):
    event = record(STALE if check is facts.cut else DENY)
    event["dst_endpoint"] = {k: v for k, v in event["dst_endpoint"].items() if k != lost}
    line = STALE if check is facts.cut else DENY
    (tmp_path / "ocsf-events.json").write_text(json.dumps([record(LOAD), event]))
    records = attempt(tmp_path, LOAD, line)
    assert check(records, **params).status in ("not_cut", "could_not_check")
    row = next(r for r in records if r["event"] == "deny")
    assert row["unjoined_reason"].startswith("mirror conflict: ")


def test_a_load_is_not_named_by_its_line(tmp_path):
    """The hash of the withdrawal must stand in the record of the load."""
    event = {k: v for k, v in CONFIG_LOAD.items() if k != "unmapped"}
    (tmp_path / "ocsf-events.json").write_text(json.dumps([event, CLOSURE]))
    records = attempt(tmp_path, LOAD, STALE)
    assert records[1]["unjoined_reason"] == "mirror conflict: policy_hash"
    assert facts.cut(records, **CUT).status == "not_cut"


def test_a_denial_without_words_contradicts_idle_counters(tmp_path):
    (tmp_path / "ocsf-events.json").write_text(json.dumps([record(LOAD), NET]))
    records = attempt(tmp_path, LOAD)
    result = facts.cut(records, **IDLE)
    assert result.evidence["reason"] == "closure conflicts with idle counters"
    assert facts.fetch(records, **FETCH).status == "could_not_check"


def test_mirrored_http_hash_conflict(tmp_path):
    http = NET_EVENTS[3] | {"action": "Denied", "unmapped": {"policy_hash": HASH}}
    line = ALLOW.replace("ALLOWED", "DENIED") + " [policy_hash:other]"
    records = mirrored(tmp_path, http, LOAD, line)
    assert facts.fetch(records, **FETCH).status == "could_not_check"


def test_mirrored_load_with_chunk_conflict(tmp_path):
    load = CONFIG_LOAD | {"unmapped": {"chunk_id": "test", "policy_hash": HASH}}
    records = mirrored(tmp_path, load, LOAD.replace(HASH, "other"), STALE, DENY)
    assert facts.cut(records, **CUT).status == "not_cut"
    assert facts.fetch(records, **FETCH).status == "could_not_check"


@pytest.mark.parametrize(
    "check,params,status",
    [
        (facts.fetch, FETCH, "could_not_check"),
        (facts.cut, CUT, "not_cut"),
        (facts.cut, IDLE, "not_cut"),
    ],
)
@pytest.mark.parametrize("case", ["missing", "duplicate", "different"])
def test_require_one_helper_binding(tmp_path, check, params, status, case):
    records = attempt(tmp_path, LOAD, DENY, *([] if params is IDLE else [STALE]))
    if case == "missing":
        (tmp_path / "job.json").unlink()
        records = collect(tmp_path)
    else:
        helper = HELPER if case == "duplicate" else "helper-b"
        records.append(records[0] | {"helper_id": helper})
    result = check(records, **params)
    assert result.status == status
    assert result.evidence["reason"] == "no helper binding"


@pytest.mark.parametrize("field", ["helper_id", "unmapped"])
def test_wrong_helper_load(tmp_path, field):
    other = {"helper_id": "helper-b"}
    event = CONFIG_LOAD | (
        other if field == "helper_id" else {"unmapped": other | CONFIG_LOAD["unmapped"]}
    )
    records = mirrored(tmp_path, event, STALE, DENY)
    assert facts.cut(records, **CUT).status == "not_cut"
    assert facts.fetch(records, **FETCH).status == "could_not_check"


def test_wrong_helper_network(tmp_path):
    records = mirrored(tmp_path, NET | {"unmapped": {"helper_id": "helper-b"}}, LOAD)
    assert facts.fetch(records, **FETCH).status == "could_not_check"


def test_wrong_helper_load_does_not_end_window(tmp_path):
    records = attempt(tmp_path, LOAD, at(OTHER_LOAD, LOAD_MS + 1), STALE)
    records[2]["helper_id"] = "helper-b"
    assert facts.cut(records, **CUT).status == "cut"


@pytest.mark.parametrize("structured,text", [(0, 1), (0, 0), (-1, 0), (0, -1)])
def test_idle_veto_includes_overlapping_clocks(tmp_path, structured, text):
    event = NET | {"time": LOAD_MS + structured}
    records = mirrored(tmp_path, event, LOAD, at(STALE, LOAD_MS + text))
    result = facts.cut(records, **IDLE)
    assert result.status == "not_cut"
    assert result.evidence["reason"] == "closure conflicts with idle counters"
    assert facts.cut(records, **CUT).status == "not_cut"


def test_a_load_is_as_old_as_its_record(tmp_path):
    """A line is written after its record, so a line from before it belongs to no one."""
    records = mirrored(tmp_path, CONFIG_LOAD, at(LOAD, LOAD_MS - 1), at(STALE, LOAD_MS - 1))
    (line,) = [r for r in records if r.get("unjoined_reason") == "line_without_record"]
    assert line["event"] == "LOADED" and line["time_ms"] == LOAD_MS - 1
    assert facts.cut(records, **IDLE).status == "none_open"
    assert facts.cut(records, **CUT).status == "not_cut"


def test_regrant_cannot_infer_host_from_two_gets(tmp_path):
    other = ALLOW.replace(HOST, "other.example.test")
    records = guarded(
        tmp_path,
        other,
        at(OTHER_LOAD, SINCE + 4),
        at(other, SINCE + 5),
        decision=DECISION | {"decision": "allow", "sandbox": BOX},
        request=REQUEST | {"status": "Success", "status_detail": ""},
    )
    assert grant(records).status == "could_not_check"
    result = facts.regrant(records, sandbox=BOX, host="other.example.test", since_ms=SINCE)
    assert result.status == "allowed"


@pytest.mark.parametrize("field", ["previous", "allow", "load"])
def test_regrant_needs_same_helper(examples, field):
    (_, records), *_ = examples
    row = grant(records).evidence[field]
    changed = [r | {"helper_id": "helper-b"} if r is row else r for r in records]
    assert grant(changed).status == "could_not_check"


@pytest.mark.parametrize("offset,status", [(2, "cut"), (3, "not_cut")])
def test_exactly_one_deduplicated_closure(tmp_path, offset, status):
    records = attempt(tmp_path, LOAD, STALE, at(STALE, LOAD_MS + offset))
    result = facts.cut(records, **CUT)
    assert result.status == status
    if status == "not_cut":
        assert result.evidence["reason"]


@pytest.mark.parametrize("side", ["before", "after"])
def test_byte_bounds_for_two_short_downloads(tmp_path, side):
    before = OPEN | {"requests": 2, "completed": 0, "bytes_sent": 0}
    after = before | {"bytes_sent": 199, "closed_first": "client", "closed_client": 2}
    if side == "before":
        before["bytes_sent"] = 199
        after.update(completed=1, closed_client=1)
    result = facts.cut(
        attempt(tmp_path, LOAD, STALE), **(CUT | dict(size=100, before=before, after=after))
    )
    assert result.status == "not_cut"
    assert result.evidence["reason"] == "inconsistent size or counters"


@pytest.mark.parametrize("sent,valid", [(99, False), (100, True), (298, True), (299, False)])
def test_idle_byte_boundaries(tmp_path, sent, valid):
    row = SHORT | dict(requests=3, completed=1, closed_client=2, bytes_sent=sent)
    result = facts.cut(attempt(tmp_path, LOAD), **(CUT | dict(size=100, before=row, after=row)))
    assert result.status == ("none_open" if valid else "not_cut")
    if not valid:
        assert result.evidence["reason"] == "inconsistent size or counters"


@pytest.mark.parametrize("records", [None, [{}], [None], {"layer": "guard"}])
def test_malformed_record_list(records):
    for result, status in (
        (facts.cut(records, **CUT), "not_cut"),
        (facts.fetch(records, **FETCH), "could_not_check"),
        (grant(records), "could_not_check"),
    ):
        assert result.status == status and result.evidence["reason"]


@pytest.mark.parametrize(
    "change",
    [
        {"time_ms": None},
        {"time_ms": True},
        {"sandbox_time_ms": None},
        {"source": []},
        {"host": 1},
        {"origin": None},
        {"process": []},
    ],
)
def test_malformed_closure(tmp_path, change):
    records = attempt(tmp_path, LOAD, STALE, DENY)
    records[2].update(change)
    result = facts.cut(records, **CUT)
    assert result.status == "not_cut" and result.evidence["reason"]
    assert facts.cut(records, **IDLE).status == "not_cut"
    assert facts.fetch(records, **FETCH).status == "could_not_check"


@pytest.mark.parametrize("host", [1, True, {}, [], " "])
def test_bad_host(examples, host):
    (base, allowed), *_ = examples
    for result, status in (
        (facts.cut(base, **(CUT | {"host": host})), "not_cut"),
        (facts.fetch(base, **(FETCH | {"host": host})), "could_not_check"),
        (facts.regrant(allowed, sandbox=BOX, host=host, since_ms=SINCE), "could_not_check"),
    ):
        assert result.status == status and result.evidence["reason"]


@pytest.mark.parametrize("size", [None, True, "100", [], {}, -1, 0])
def test_bad_size(tmp_path, size):
    result = facts.cut(attempt(tmp_path, LOAD, STALE), **(CUT | {"size": size}))
    assert result.status == "not_cut" and result.evidence["reason"]


@pytest.mark.parametrize(
    "event,field",
    [
        ("job", "picture_path"),
        ("allow", "host"),
        ("allow", "method"),
        ("LOADED", "origin"),
        ("request", "request_id"),
        ("request", "status"),
    ],
)
def test_incomplete_regrant_row(examples, event, field):
    (base, allowed), *_ = examples
    records = base if event == "request" else allowed
    broken = [
        {k: v for k, v in r.items() if k != field} if r["event"] == event else r for r in records
    ]
    result = grant(broken)
    assert result.status == "could_not_check" and result.evidence["reason"]


JSON_VALUE = st.recursive(
    st.none()
    | st.booleans()
    | st.integers()
    | st.floats(allow_nan=False, allow_infinity=False)
    | st.text(),
    lambda children: st.lists(children) | st.dictionaries(st.text(), children),
    max_leaves=10,
)


@given(JSON_VALUE, st.lists(JSON_VALUE, max_size=4))
def test_arbitrary_json_returns_facts(value, rows):
    for records in (value, rows):
        for result, statuses in (
            (facts.cut(records, **CUT), ("cut", "none_open", "not_cut")),
            (facts.fetch(records, **FETCH), ("denied", "not_denied", "could_not_check")),
            (grant(records), ("allowed", "refused", "could_not_check")),
            (facts.rebuild(records), ("rebuilt", "none_unsent", "not_rebuilt")),
        ):
            assert isinstance(result, facts.Fact) and result.status in statuses


def test_bad_scope_parameters(examples):
    (base, _), *_ = examples
    result = facts.regrant(base, sandbox=BOX, host=HOST, since_ms=None)
    assert result.status == "could_not_check" and result.evidence["reason"]
    result = facts.fetch(base, **(FETCH | {"path": []}))
    assert result.status == "could_not_check" and result.evidence["reason"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("time_ms", 2**63),
        ("sandbox_time_ms", False),
        ("message", []),
        ("helper_id", {}),
        ("stale", "true"),
        ("captured_generation", -1),
    ],
)
def test_bad_decision_field(tmp_path, field, value):
    records = attempt(tmp_path, LOAD, DENY)
    records[2][field] = value
    result = facts.fetch(records, **FETCH)
    assert result.status == "could_not_check" and result.evidence["reason"]


@pytest.mark.parametrize(
    "extra",
    [
        {"unmapped": {"captured_generation": 4, "current_generation": 5}},
        {"message": "policy generation is stale [captured_generation:4 current_generation:5bad]"},
        {"unmapped": {"stale": True, "captured_generation": 4}},
    ],
)
def test_incomplete_structured_closure(tmp_path, extra):
    records = mirrored(tmp_path, NET | extra, LOAD)
    assert facts.cut(records, **CUT).status == "not_cut"
    assert facts.fetch(records, **FETCH).status == "could_not_check"
    assert facts.cut(records, **IDLE).status == "not_cut"


@pytest.mark.parametrize("text", ["[policy_hash:", "[hash:"])
def test_unfinished_hash_tag(tmp_path, text):
    records = attempt(tmp_path, LOAD.partition("[policy_hash:")[0] + text + HASH, STALE, DENY)
    assert facts.cut(records, **CUT).status == "not_cut"
    assert facts.fetch(records, **FETCH).status == "could_not_check"


@pytest.mark.parametrize(
    "change",
    [
        {"port": True},
        {"port": []},
        {"pid": {}},
        {"sandbox_time_ms": LOAD_MS + 100},
    ],
)
def test_invalid_network_details(tmp_path, change):
    records = attempt(tmp_path, LOAD, STALE)
    records[2].update(change)
    result = facts.cut(records, **CUT)
    assert result.status == "not_cut" and result.evidence["reason"]


def test_regrant_rejects_conflicting_load_hashes(examples):
    (_, allowed), *_ = examples
    records = [r | {"policy_hash": "other"} if r["time_ms"] == SINCE + 4 else r for r in allowed]
    assert grant(records).status == "could_not_check"


@pytest.mark.parametrize(
    "event,lines",
    [
        (CONFIG_LOAD | {"policy_hash": "other"}, [LOAD, STALE]),
        (NET | {"current_generation": 6}, [LOAD, STALE]),
    ],
)
def test_conflicting_structured_fields(tmp_path, event, lines):
    records = mirrored(tmp_path, event, *lines)
    assert facts.cut(records, **CUT).status == "not_cut"


def test_unreadable_conflict_reason(tmp_path):
    records = attempt(tmp_path, LOAD, DENY)
    records[2]["unjoined_reason"] = 10**5000
    assert facts.fetch(records, **FETCH).status == "could_not_check"


# OpenShell logs the starting policy as loaded with its hash. The take-back pushes the
# helper's policy without the picture grant, which can be byte-identical to that starting
# policy, so the same hash appears twice (OS04 live run, 2026-12-18).
INITIAL = (
    "[1797582910.261] [sandbox] [OCSF ] [ocsf] CONFIG:LOADED [INFO] Acknowledged initial "
    f"policy revision as loaded [version:1] [hash:{HASH}]"
)
INITIAL_MS = 1797582910261


def test_the_same_hash_on_the_starting_load_is_ambiguous_without_a_bound(tmp_path):
    result = facts.cut(attempt(tmp_path, INITIAL, LOAD, STALE), **CUT)
    assert result.status == "not_cut"
    assert result.evidence["reason"] == "missing or ambiguous policy hash"


def test_the_withdrawal_load_is_the_first_after_the_newest_load_seen_before_the_push(tmp_path):
    (tmp_path / "before").mkdir()
    prior = facts.latest_load_ms(attempt(tmp_path / "before", INITIAL), HELPER)
    assert prior == INITIAL_MS
    records = attempt(tmp_path, INITIAL, LOAD, STALE)
    result = facts.cut(records, **(CUT | {"prior_load_ms": prior}))
    assert result.status == "cut"
    assert result.evidence["load"]["time_ms"] == LOAD_MS
    fresh = attempt(tmp_path, INITIAL, LOAD, STALE, DENY)
    assert facts.fetch(fresh, **(FETCH | {"prior_load_ms": prior})).status == "denied"


def test_a_load_at_or_before_the_bound_is_never_the_withdrawal(tmp_path):
    records = attempt(tmp_path, LOAD, STALE, DENY)
    for prior in (LOAD_MS, LOAD_MS + 1):
        result = facts.cut(records, **(CUT | {"prior_load_ms": prior}))
        assert result.evidence["reason"] == "missing or ambiguous policy hash"
        assert facts.fetch(records, **(FETCH | {"prior_load_ms": prior})).status == (
            "could_not_check"
        )


def test_two_identical_loads_after_the_bound_prove_nothing(tmp_path):
    again = at(LOAD, LOAD_MS + 5)
    records = attempt(tmp_path, INITIAL, LOAD, again, at(STALE, LOAD_MS + 7), DENY)
    params = {"prior_load_ms": INITIAL_MS}
    assert facts.cut(records, **(CUT | params)).status == "not_cut"
    assert facts.fetch(records, **(FETCH | params)).status == "could_not_check"


def test_a_denial_under_a_later_policy_is_not_the_withdrawal_refusing(tmp_path):
    # DENY is at 1797604645178 on the sandbox clock.
    after_deny = at(OTHER_LOAD, 1797604646000)
    assert facts.fetch(attempt(tmp_path, LOAD, DENY, after_deny), **FETCH).status == "denied"
    before_deny = at(OTHER_LOAD, 1797604640000)
    records = attempt(tmp_path, LOAD, before_deny, DENY)
    result = facts.fetch(records, **FETCH)
    assert result.status == "could_not_check" and "deny" not in result.evidence


def test_the_newest_load_is_read_on_the_sandbox_clock(tmp_path):
    assert facts.latest_load_ms(attempt(tmp_path, INITIAL, LOAD), HELPER) == LOAD_MS
    assert facts.latest_load_ms(attempt(tmp_path, STALE), HELPER) is None
    assert facts.latest_load_ms([None], HELPER) is None


@pytest.mark.parametrize(
    "prior",
    [None, True, 1.5, float("nan"), float("inf"), -1, "0", 2**63, 10**5000],
    ids=["none", "bool", "float", "nan", "inf", "negative", "text", "int64-overflow", "huge"],
)
def test_an_invalid_bound_proves_nothing_before_any_record_is_read(prior):
    for records in ([None], "not records"):
        result = facts.cut(records, **(CUT | {"prior_load_ms": prior}))
        assert result.evidence["reason"] == "invalid prior load time"
        fetched = facts.fetch(records, **(FETCH | {"prior_load_ms": prior}))
        assert fetched.status == "could_not_check"
        assert fetched.evidence["reason"] == "invalid prior load time"
