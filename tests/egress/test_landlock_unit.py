"""The file comparison needs no container or writes outside pytest's temp folder."""

import errno
from unittest.mock import Mock

import pytest

from tests.live import test_landlock_control as control
from tests.live.probes import landlock

PATHS = ("/sandbox", "/etc", "/usr", "/home", "/")


def sample(*denied):
    return {
        "uid": 1000,
        "gid": 1000,
        "writes": {
            path: {"observed": "denied", "detail": "EACCES"}
            if path in denied
            else {"observed": "allowed", "detail": "wrote"}
            for path in PATHS
        },
    }


def test_only_a_distinguishing_denial_counts():
    plain = sample("/etc", "/usr", "/")
    rows = control.compare(sample(*PATHS[1:]), plain)
    assert [row["path"] for row in rows] == list(PATHS)
    assert [row["path"] for row in rows if row["landlock_evidence"]] == ["/home"]
    assert [row["expected"] for row in rows] == ["allowed"] + ["denied"] * 4
    assert control.failures(rows) == []


def test_all_unix_denials_are_inconclusive():
    rows = control.compare(sample(*PATHS[1:]), sample(*PATHS[1:]))
    assert not any(row["landlock_evidence"] for row in rows)
    assert control.failures(rows) == []


def test_expose_all_bad_writes_and_control_errors():
    plain = sample()
    plain["writes"]["/usr"] = {"observed": "error", "detail": "ENOENT"}
    rows = control.compare(sample("/sandbox", "/usr", "/"), plain)
    assert control.failures(rows) == ["/sandbox", "/etc", "/usr", "/home"]
    assert [row["path"] for row in rows if row["landlock_evidence"]] == ["/"]


@pytest.mark.parametrize("field", ["uid", "gid", "writes"])
def test_refuse_missing_paths_and_wrong_user(field):
    plain = sample()
    plain[field] = {} if field == "writes" else 0
    with pytest.raises(ValueError):
        control.compare(sample(), plain)


def test_file_is_written_then_removed(tmp_path):
    assert landlock.write(str(tmp_path))["observed"] == "allowed"
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("code", [errno.EACCES, errno.EPERM, errno.EROFS, errno.ENOENT])
def test_classify_file_errors(code, tmp_path, monkeypatch):
    monkeypatch.setattr(landlock, "NamedTemporaryFile", Mock(side_effect=OSError(code, "private")))
    assert landlock.write(str(tmp_path)) == {
        "observed": "error" if code == errno.ENOENT else "denied",
        "detail": errno.errorcode[code],
    }


def test_read_only_mount_is_not_landlock_evidence():
    sandbox = sample(*PATHS[1:])
    sandbox["writes"]["/usr"]["detail"] = "EROFS"
    rows = control.compare(sandbox, sample())
    assert not rows[2]["landlock_evidence"]


def test_cleanup_error_cannot_turn_a_successful_write_into_a_denial(tmp_path, monkeypatch):
    output = Mock()
    output.__enter__ = Mock(return_value=output)
    output.__exit__ = Mock(side_effect=PermissionError(errno.EACCES, "cleanup"))
    monkeypatch.setattr(landlock, "NamedTemporaryFile", Mock(return_value=output))
    assert landlock.write(str(tmp_path))["observed"] == "error"
