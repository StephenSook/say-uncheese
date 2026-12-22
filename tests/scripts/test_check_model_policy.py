"""Check the hosted model policy verdict on model lists held in memory."""

from datetime import UTC, datetime
from http.client import IncompleteRead

import pytest

from scripts import check_model_policy as policy
from services.workshop.hosted_models import HOSTED_FALLBACKS, HOSTED_MODEL

DEFAULTS = (HOSTED_MODEL, *HOSTED_FALLBACKS)


def row(model, retention=False, training=False, tools=True):
    return {
        "id": model,
        "data_retention": retention,
        "data_used_for_training": training,
        "supports_tool_calling": tools,
    }


def listing(*rows, padding=policy.FLOOR):
    # A real list has hundreds of rows. Pad it so the floor check passes.
    extra = [row(f"other/model-{n}") for n in range(padding)]
    return {"data": [*rows, *extra]}


def test_clean_list_passes():
    ok, lines = policy.verdict(listing(*map(row, DEFAULTS)), DEFAULTS)
    assert ok
    assert len(lines) == len(DEFAULTS)
    assert all(line.startswith("PASS ") for line in lines)


@pytest.mark.parametrize(
    ("broken", "message"),
    [
        (row(HOSTED_MODEL, retention=True), "keeps data"),
        (row(HOSTED_MODEL, training=True), "trains on data"),
        (row(HOSTED_MODEL, tools=False), "no tool calls"),
        # A missing or unreadable field is never a pass.
        ({"id": HOSTED_MODEL}, "keeps data"),
        ({**row(HOSTED_MODEL), "data_used_for_training": None}, "trains on data"),
        ({**row(HOSTED_MODEL), "data_retention": "false"}, "keeps data"),
    ],
)
def test_one_bad_field_fails(broken, message):
    rows = [broken, *map(row, HOSTED_FALLBACKS)]
    ok, lines = policy.verdict(listing(*rows), DEFAULTS)
    assert not ok
    assert lines[0].startswith("FAIL ") and message in lines[0]
    assert all(line.startswith("PASS ") for line in lines[1:])


@pytest.mark.parametrize(
    ("retires", "message"),
    [
        (int(datetime(2027, 1, 7, tzinfo=UTC).timestamp()), "retires 2027-01-07"),
        ("soon", "unreadable retirement date"),
        # Only whole seconds count. Anything int() would bend into a number does not.
        ("1_900_000_000", "unreadable retirement date"),
        (1.9e9, "unreadable retirement date"),
        (" 1900000000", "unreadable retirement date"),
        (True, "unreadable retirement date"),
        # A negative time is 1969, so it fails as an early retirement.
        (-1, "retires 1969-12-31"),
    ],
)
def test_early_retirement_fails(retires, message):
    rows = [{**row(HOSTED_MODEL), "retires": retires}, *map(row, HOSTED_FALLBACKS)]
    ok, lines = policy.verdict(listing(*rows), DEFAULTS)
    assert not ok
    assert message in lines[0]


@pytest.mark.parametrize("text", [True, False])
def test_late_retirement_passes(text):
    later = int(datetime(2027, 6, 1, tzinfo=UTC).timestamp())
    rows = [{**row(HOSTED_MODEL), "retires": str(later) if text else later}]
    rows += map(row, HOSTED_FALLBACKS)
    assert policy.verdict(listing(*rows), DEFAULTS)[0]


def test_no_retirement_date_means_none_is_planned():
    # The real list gives null for models with no planned retirement.
    rows = [{**row(HOSTED_MODEL), "retires": None}, *map(row, HOSTED_FALLBACKS)]
    assert policy.verdict(listing(*rows), DEFAULTS)[0]


def test_missing_model_fails():
    ok, lines = policy.verdict(listing(*map(row, HOSTED_FALLBACKS)), DEFAULTS)
    assert not ok
    assert lines[0] == f"FAIL {HOSTED_MODEL}: not in the model list"


@pytest.mark.parametrize(
    "model", ["nvidia/nemotron-3-ultra-550b-a55b", "NVIDIA/nemotron-3-ultra-550b-a55b"]
)
def test_nvidia_trial_host_fails_even_when_listed_clean(model):
    # NVIDIA's own API runs under trial terms that forbid production use.
    ok, lines = policy.verdict(listing(row(model)), (model,))
    assert not ok
    assert "trial terms" in lines[0]


def test_rows_without_an_id_do_not_count_toward_the_floor():
    data = listing(*map(row, DEFAULTS), padding=0)
    data["data"] += [{} for _ in range(policy.FLOOR)]
    ok, lines = policy.verdict(data, DEFAULTS)
    assert not ok
    assert lines == [f"FAIL model list has {len(DEFAULTS)} rows, expected at least {policy.FLOOR}"]


def test_repeated_json_key_is_unreadable():
    # json.loads keeps the last value, so a row could say both true and false.
    body = b'{"data": [{"id": "a", "data_retention": true, "data_retention": false}]}'
    with pytest.raises(ValueError, match="repeated key"):
        policy.parse(body)


def test_parse_reads_a_clean_body():
    assert policy.parse(b'{"data": [{"id": "a"}]}') == {"data": [{"id": "a"}]}


def test_repeated_model_fails():
    rows = [*map(row, DEFAULTS), row(HOSTED_MODEL, training=True)]
    ok, lines = policy.verdict(listing(*rows), DEFAULTS)
    assert not ok
    assert "listed 2 times" in lines[0]


@pytest.mark.parametrize("data", [None, [], {}, {"data": None}, {"data": "x"}])
def test_unreadable_list_fails(data):
    ok, lines = policy.verdict(data, DEFAULTS)
    assert not ok
    assert lines == ["FAIL unreadable model list"]


def test_short_list_fails():
    # A cut or cached sample of the list cannot prove a model is clean.
    data = listing(*map(row, DEFAULTS), padding=0)
    ok, lines = policy.verdict(data, DEFAULTS)
    assert not ok
    assert lines == [f"FAIL model list has {len(DEFAULTS)} rows, expected at least {policy.FLOOR}"]


def test_no_models_to_check_fails():
    ok, lines = policy.verdict(listing(), ())
    assert not ok
    assert lines == ["FAIL no models to check"]


def test_default_models_avoid_the_nvidia_trial_host():
    assert not [model for model in DEFAULTS if model.startswith("nvidia/")]
    assert len(set(DEFAULTS)) == len(DEFAULTS)


@pytest.mark.parametrize("error", [OSError("down"), ValueError("bad json"), IncompleteRead(b"")])
def test_main_fails_when_the_list_cannot_be_read(monkeypatch, capsys, error):
    def broken(*args, **kwargs):
        raise error

    monkeypatch.setattr(policy, "read_models", broken)
    assert policy.main([]) == 1
    assert capsys.readouterr().out.startswith("FAIL could not read the model list")


def test_main_checks_the_product_defaults(monkeypatch, capsys):
    monkeypatch.setattr(policy, "read_models", lambda: listing(*map(row, DEFAULTS)))
    assert policy.main([]) == 0
    out = capsys.readouterr().out
    assert all(f"PASS {model}" in out for model in DEFAULTS)


def test_main_checks_named_models(monkeypatch, capsys):
    named = "fireworks/other-model"
    monkeypatch.setattr(policy, "read_models", lambda: listing(row(named, training=True)))
    assert policy.main(["--model", named]) == 1
    assert f"FAIL {named}: trains on data" in capsys.readouterr().out


def test_the_scheduled_watch_runs_this_check():
    from pathlib import Path

    import yaml

    workflow = yaml.safe_load(Path(".github/workflows/live-probe.yml").read_text())
    job = workflow["jobs"]["model-policy"]
    assert "needs" not in job and "if" not in job
    assert [step.get("run") for step in job["steps"]][-1] == (
        "python3 -I scripts/check_model_policy.py"
    )
