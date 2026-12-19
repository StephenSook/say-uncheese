"""The control rule lives in the product tree; product code never imports eval code."""

import re
from pathlib import Path

import pytest

from services.broker.control_policy import CONTROL_RULE, PolicyError, control_policy

REPO = Path(__file__).resolve().parents[2]
BASE = REPO / "policy" / "helper.base.yaml"


def test_services_never_import_the_eval_package():
    files = sorted((REPO / "services").rglob("*.py"))
    assert len(files) > 50  # walked the real tree, not an empty folder
    pattern = re.compile(r"^\s*(from eval[ .]|import eval\b)", re.M)
    offenders = [str(f.relative_to(REPO)) for f in files if pattern.search(f.read_text())]
    assert offenders == []


def test_control_policy_adds_only_the_control_rule(tmp_path):
    out = control_policy(BASE, "Backgrounds.Example.test", tmp_path / "p.yaml")
    text = out.read_text()
    assert text.startswith(BASE.read_text().rstrip("\n"))
    assert text.endswith(CONTROL_RULE.format(host="backgrounds.example.test"))


@pytest.mark.parametrize("host", ["", "bad host", "x/y", "a_b.test"])
def test_control_policy_refuses_odd_hosts(tmp_path, host):
    with pytest.raises(PolicyError):
        control_policy(BASE, host, tmp_path / "p.yaml")
