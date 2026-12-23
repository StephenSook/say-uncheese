"""C17: the saved run's helper-1 session is OpenClaw's own log, and it matches the run's records."""

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUN = "20261220T183704.521677Z"
SESSION = ROOT / "evidence/openclaw-session" / RUN / "helper-1.transcript.jsonl"
NOTE = SESSION.with_name("README.md")
RECORDS = ROOT / "evidence/core-scene" / RUN / "records.json"
MODEL = "nvidia/nemotron-3-ultra-550b-a55b"


def rows():
    return [json.loads(line) for line in SESSION.read_text().splitlines()]


def messages(role):
    return [r["event"]["message"] for r in rows() if r["message_role"] == role]


def agent_call():
    (call,) = [
        r["record"]
        for r in json.loads(RECORDS.read_text())
        if r["record"]["layer"] == "agent" and r["record"]["event"] == "call"
    ]
    return call


def line(number):
    return json.loads(SESSION.read_text().splitlines()[number - 1])["event"]["message"]


def test_the_session_is_one_openclaw_session_in_order():
    data = rows()
    assert len({r["session_id"] for r in data}) == 1
    assert [r["seq"] for r in data] == list(range(len(data)))
    assert data[0]["event"]["type"] == "session"
    changes = [r["event"] for r in data if r["event"]["type"] == "model_change"]
    assert [(c["provider"], c["modelId"]) for c in changes] == [("requesty", MODEL)]


def test_every_reply_came_from_the_hosted_model():
    replies = messages("assistant")
    assert replies
    for reply in replies:
        assert (reply["provider"], reply["model"]) == ("requesty", MODEL)
        assert reply["responseId"].startswith("rqsty-cmpl-")


def test_the_cited_lines_are_the_call_and_result_in_the_records():
    call = agent_call()
    assert (call["source"], call["result_source"]) == ("transcript.jsonl:20", "transcript.jsonl:21")
    (tool,) = line(20)["content"]
    assert tool["type"] == "toolCall" and tool["name"] == call["tool"] == "exec"
    assert tool["id"] == call["tool_call_id"]
    assert tool["arguments"]["command"] == call["command"]
    result = line(21)
    assert result["toolCallId"] == call["tool_call_id"]
    assert result["details"]["exitCode"] == call["exit_code"] == 8
    assert result["content"][0]["text"] == call["result"]


def test_the_helper_asked_was_allowed_was_cut_and_stopped():
    outputs = [m["content"][0]["text"].split("\n")[0] for m in messages("toolResult")]
    assert outputs[1:] == [
        "NO_ACCESS",
        "No denial hint for the worker. Using the broker host, port and binary. "
        "The human must re-check the path against the job.",
        "CUT",
    ]
    assert "APPROVED_AND_RELOADED" in messages("toolResult")[2]["content"][0]["text"]
    assert messages("assistant")[-1]["content"] == [{"type": "text", "text": "CUT"}]


def test_only_the_picture_path_was_changed_and_the_note_says_so():
    text = SESSION.read_text()
    assert text.count("/p/REDACTED-picture-path") == 3
    note = NOTE.read_text()
    assert hashlib.sha256(SESSION.read_bytes()).hexdigest() in note
    assert "replaced with\n`/p/REDACTED-picture-path`" in note
