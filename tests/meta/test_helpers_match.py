"""Each helper in the default workshop has a different drawing."""

import json
import os
import secrets
from pathlib import Path
from unittest.mock import patch

from services.workshop.live import LiveSettings
from services.workshop.service import _HELPERS


def test_helpers_match(tmp_path):
    # Read the worker default even when this machine runs a smaller workshop.
    settings = {
        "SAY_UNCHEESE_ORIGIN_ROOT": str(tmp_path / "origin"),
        "SAY_UNCHEESE_EVIDENCE_ROOT": str(tmp_path / "evidence"),
        "SAY_UNCHEESE_PICTURE_HOST": "picture.example.test",
        "SAY_UNCHEESE_BACKGROUND_HOST": "background.example.test",
        "SAY_UNCHEESE_PICTURE_ADMIN": "http://127.0.0.1:8090",
        "PICTURE_ADMIN_TOKEN": secrets.token_urlsafe(),
    }
    with patch.dict(os.environ, settings, clear=True):
        count = LiveSettings.from_env().helper_count

    data = json.loads(Path("design/cards.json").read_text())
    helpers = data["helpers"]
    assert helpers.keys() == _HELPERS
    assert len(helpers) == len(set(helpers.values())) == count
    assert set(helpers.values()) <= data["art"].keys()
