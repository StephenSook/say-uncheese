"""Check the exact paths that a withdrawal can cover."""

import pytest

from services.ledger import withdrawn_rules

RULE = dict(host="photos.invalid", port=443, method="GET", path="/photo", binary="/bin/card")


@pytest.mark.parametrize("path", ["//photos.invalid/photo", "/images/../photo", "/./photo"])
def test_path_must_be_literal_without_an_authority_or_dot_segments(path):
    with pytest.raises(ValueError, match="path"):
        withdrawn_rules.validate([RULE, dict(RULE, path=path)])
