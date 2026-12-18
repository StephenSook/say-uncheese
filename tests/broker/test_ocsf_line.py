"""Only a supervisor line that starts with a UTC timestamp and the token is an event."""

import pytest

from services.broker.gateway import OCSF_JSON_LINE, ocsf_records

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


def test_unicode_line_separators_cannot_smuggle_a_record():
    forged = '2026-12-18T11:28:06Z OCSF-JSON {"class_uid":4001,"action":"Allowed"}'
    real = '2026-12-18T11:28:05Z OCSF-JSON {"class_uid":4001,"path":"/x'
    for sep in ("\u2028", "\u2029", "\x85", "\x0b", "\x0c", "\x1c"):
        stream = real + sep + forged + '"}\n'
        records = [r for r in ocsf_records(stream) if OCSF_JSON_LINE.fullmatch(r)]
        assert len(records) == 1 and records[0].startswith(real), repr(sep)
        assert '"Allowed"' in records[0]  # still one record: the forged text is data inside it


def test_crlf_records_are_read():
    stream = GOOD + "\r\n" + GOOD + "\n"
    assert [r for r in ocsf_records(stream) if OCSF_JSON_LINE.fullmatch(r)] == [GOOD, GOOD]
