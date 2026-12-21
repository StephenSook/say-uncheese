"""The file comparison needs no container or writes outside pytest's temp folder."""

import errno
from unittest.mock import Mock

import pytest

from tests.live import test_landlock_control as control
from tests.live.probes import landlock

# /var/tmp and /dev/shm are writable by everyone in a plain container but are not in the
# helper policy's read_write list, so only Landlock can refuse them.
PATHS = ("/sandbox", "/tmp", "/var/tmp", "/dev/shm", "/etc", "/usr", "/home", "/")
UNIX = ("/etc", "/usr", "/home", "/")
NO_EVIDENCE = "no write refused only by Landlock"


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


def test_the_probe_covers_the_policy_paths():
    assert landlock.PATHS == PATHS
    assert control.ALLOWED == {"/sandbox", "/tmp"}


def test_only_a_distinguishing_denial_counts():
    rows = control.compare(sample(*PATHS[2:]), sample(*UNIX))
    assert [row["path"] for row in rows] == list(PATHS)
    assert [row["path"] for row in rows if row["landlock_evidence"]] == ["/var/tmp", "/dev/shm"]
    assert [row["expected"] for row in rows] == ["allowed"] * 2 + ["denied"] * 6
    assert control.failures(rows) == []


def test_all_unix_denials_prove_nothing():
    # CI run 50778439592: the control already refused every denied path, so the test
    # passed without a single write that only Landlock refused.
    rows = control.compare(sample(*UNIX), sample(*UNIX))
    assert not any(row["landlock_evidence"] for row in rows)
    assert control.failures(rows) == ["/var/tmp", "/dev/shm", NO_EVIDENCE]


def test_expose_all_bad_writes_and_control_errors():
    plain = sample(*UNIX)
    plain["writes"]["/usr"] = {"observed": "error", "detail": "ENOENT"}
    rows = control.compare(sample("/sandbox", "/var/tmp", "/usr", "/"), plain)
    assert control.failures(rows) == ["/sandbox", "/dev/shm", "/etc", "/usr", "/home"]
    assert [row["path"] for row in rows if row["landlock_evidence"]] == ["/var/tmp"]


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
    sandbox = sample(*PATHS[2:])
    sandbox["writes"]["/var/tmp"]["detail"] = "EROFS"
    rows = control.compare(sandbox, sample(*UNIX))
    assert not rows[2]["landlock_evidence"]


def test_cleanup_error_cannot_turn_a_successful_write_into_a_denial(tmp_path, monkeypatch):
    output = Mock()
    output.__enter__ = Mock(return_value=output)
    output.__exit__ = Mock(side_effect=PermissionError(errno.EACCES, "cleanup"))
    monkeypatch.setattr(landlock, "NamedTemporaryFile", Mock(return_value=output))
    assert landlock.write(str(tmp_path))["observed"] == "error"
