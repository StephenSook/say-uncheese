"""Run the warm turns without a gateway, a listener or a model."""

import json
from dataclasses import replace

import pytest

from services.broker import helpers
from services.broker.openclaw_profile import HelperProfile
from services.ledger import Ledger
from services.renderer_py.render import CARDS
from services.workshop.live import LiveEnvironment
from tests.broker.test_helpers import done, reply
from tests.workshop import test_live_environment

stack = test_live_environment.stack


@pytest.fixture
def warm_room(stack, monkeypatch):
    config = replace(stack.settings.config, ready_room=True)
    settings = replace(stack.settings, config=config, helper_count=len(CARDS))
    messages = {}
    replies = {
        "helper-1": reply('Checked.\n  "Welcome to our street!"   \n  '),
        "helper-2": reply("Warm wishes\nA new photo!"),
        "helper-3": done(""),
    }

    def turn(profile, session, message, timeout):
        messages.setdefault(profile.name, []).append(message)
        stack.boxes[session] = ["box-" + profile.name]
        return replies[profile.name]

    monkeypatch.setattr(HelperProfile, "agent_turn", turn)
    monkeypatch.setattr(helpers.HelperRunner, "nodename", lambda self, box: box[-1].zfill(12))
    return settings, messages


def test_waiting_room_greetings(warm_room, tmp_path):
    settings, messages = warm_room
    path = tmp_path / "waiting.db"
    Ledger(path).close()
    env = LiveEnvironment("", path, settings)
    env._warm_helpers()
    assert env.greetings == {"globe-v1": "Welcome to our street!"}
    lines = ["Welcome to our street!", "A new photo!", ""]
    for i, (design, line) in enumerate(zip(CARDS, lines, strict=True)):
        helper = f"helper-{i + 1}"
        assert messages[helper] == [helpers.greeting_message(design)]
        [folder] = (env.root / "attempts").glob(f"*-{helper}")
        assert json.loads((folder / "turn-warm.json").read_text()) == env.warm_turns[helper]
        saved = json.loads((folder / "greeting.json").read_text())
        assert saved["template"] == design and saved["line"] == line
        assert bool(saved["fix"]) == (i != 0)


def test_ordinary_room_keeps_the_original_warm_message(warm_room, stack):
    settings, messages = warm_room
    env = LiveEnvironment("visitor", stack.path, settings)
    env._warm_helpers()
    assert env.greetings == {}
    assert len(messages) == len(CARDS)
    for turns in messages.values():
        assert turns == ["Use exec to run `uname -n`. Reply with only its output."]
    assert not list((env.root / "attempts").glob("*/greeting.json"))
