"""Keep workshop doubles outside the product."""

import re
from pathlib import Path


def test_product_does_not_reference_doubles():
    files = list(Path("services/workshop").rglob("*.py"))
    assert {p.name for p in files} >= {"environment.py", "service.py", "config.py"}
    forbidden = re.compile(r"RecordingEnvironment|\btests\s*\.|\b(?:from|import)\s+tests\b")
    for path in files:
        assert not forbidden.search(path.read_text()), path
