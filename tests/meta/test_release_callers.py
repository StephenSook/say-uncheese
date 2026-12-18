"""Keep the host's release checks in the rebuild broker."""

import ast
from pathlib import Path

import pytest


def check_callers(services):
    paths = sorted(services.rglob("*.py"))
    rebuild = services / "broker/rebuild.py"
    assert rebuild in paths and services / "ledger/ledger.py" in paths
    errors = []
    for path in paths:
        tree = ast.parse(path.read_bytes(), filename=str(path))
        for call in ast.walk(tree):
            if not isinstance(call, ast.Call) or path == rebuild:
                continue
            site = f"{path.relative_to(services)}:{call.lineno}"
            if any(kw.arg == "host_checked_digest" for kw in call.keywords):
                errors.append(f"{site} passes host_checked_digest")
            match call.func:
                case (
                    ast.Attribute(attr="record_release_check") | ast.Name(id="record_release_check")
                ):
                    if not path.is_relative_to(services / "ledger"):
                        errors.append(f"{site} calls record_release_check")
    assert not errors, "\n".join(errors)


def test_release_callers():
    check_callers(Path(__file__).resolve().parents[2] / "services")


@pytest.mark.parametrize(
    "path,source",
    [
        ("ledger/other.py", "send(v, fence, host_checked_digest=digest)"),
        ("broker/other.py", "db.record_release_check(v, False)"),
        ("other.py", "record_release_check(v, False)"),
    ],
)
def test_rejects_planted_call(tmp_path, path, source):
    (tmp_path / "ledger").mkdir()
    (tmp_path / "broker").mkdir()
    (tmp_path / "ledger/ledger.py").write_text("db.record_release_check(v, False)")
    (tmp_path / "broker/rebuild.py").write_text("db.send(v, fence, host_checked_digest=digest)")
    check_callers(tmp_path)
    (tmp_path / path).write_text(source)
    with pytest.raises(AssertionError, match=path):
        check_callers(tmp_path)
