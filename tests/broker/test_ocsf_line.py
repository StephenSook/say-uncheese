"""Only a supervisor line that starts with a UTC timestamp and the token is an event."""

import pytest

from services.broker.gateway import OCSF_JSON_LINE

GOOD = '2026-12-18T11:28:05.824Z OCSF-JSON {"class_uid":4001,"action":"Denied"}'


@pytest.mark.parametrize(
    "line",
    [GOOD, '2026-12-18T11:28:05Z OCSF-JSON {"class_uid":5019}'],
)
def test_real_supervisor_lines_match(line):
    m = OCSF_JSON_LINE.match(line)
    assert m and m.group(1).startswith("{") and m.group(1).endswith("}")


@pytest.mark.parametrize(
    "line",
    [
        "x " + GOOD,  # anything before the timestamp
        'OCSF-JSON {"class_uid":4001}',  # no timestamp
        GOOD + " trailing",  # anything after the object
        '2026-12-18 11:28:05Z OCSF-JSON {"class_uid":4001}',  # not RFC 3339
        '2026-12-18T11:28:05.824+01:00 OCSF-JSON {"class_uid":4001}',  # not UTC
        "2026-12-18T11:28:05.824Z OCSF NET:OPEN [MED] DENIED example.com",  # shorthand
    ],
)
def test_forged_or_other_lines_do_not_match(line):
    assert OCSF_JSON_LINE.match(line) is None
