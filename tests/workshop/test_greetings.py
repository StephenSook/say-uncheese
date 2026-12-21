"""Run the warm turns without a gateway, a listener or a model."""

import json
from collections import Counter
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from threading import Event

import pytest

from services.broker import helpers
from services.broker.grants import Approved
from services.broker.openclaw_profile import HelperProfile
from services.broker.rebuild import rebuild_after
from services.ledger import Ledger
from services.renderer_py.render import CARDS, approved_recipe, grant, render
from services.workshop.environment import TakeBackOutcome
from services.workshop.live import LiveEnvironment
from services.workshop.service import Workshops
from tests.api.test_images import PNG
from tests.broker.test_helpers import done, reply, shown
from tests.card_intake.test_server import request
from tests.workshop import test_live_environment
from tests.workshop.test_service import drafts

stack = test_live_environment.stack


@pytest.fixture
def warm_room(stack, monkeypatch):
    config = replace(stack.settings.config, ready_room=True)
    settings = replace(stack.settings, config=config, helper_count=len(CARDS))
    messages = {}
    replies = {
        "helper-1": reply('Checked.\nGREETING:  "Welcome to our street!"   \n  '),
        "helper-2": reply("GREETING: A new photo!"),
        "helper-3": OSError("no model"),
    }

    def turn(profile, session, message, timeout):
        messages.setdefault(profile.name, []).append(message)
        stack.boxes[session] = ["box-" + profile.name]
        if message == helpers.WARM_MESSAGE:
            return done("")
        assert timeout == 60  # An unused room has 300 seconds for its whole start.
        if isinstance(replies[profile.name], Exception):
            raise replies[profile.name]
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
    assert list(env.bindings) == ["helper-1", "helper-2", "helper-3"]
    lines = ["Welcome to our street!", "A new photo!", None]
    for i, (design, line) in enumerate(zip(CARDS, lines, strict=True)):
        helper = f"helper-{i + 1}"
        assert messages[helper] == [helpers.WARM_MESSAGE, helpers.greeting_message(design)]
        [folder] = (env.root / "attempts").glob(f"*-{helper}")
        assert json.loads((folder / "turn-warm.json").read_text()) == env.warm_turns[helper]
        saved = json.loads((folder / "greeting.json").read_text())
        assert saved["template"] == design and saved["line"] == line
        assert bool(saved["fix"]) == (i == 1)
        assert saved.get("error") == ("OSError" if i == 2 else None)


def test_ordinary_room_keeps_the_original_warm_message(warm_room, stack):
    settings, messages = warm_room
    env = LiveEnvironment("visitor", stack.path, settings)
    env._warm_helpers()
    assert env.greetings == {}
    assert len(messages) == len(CARDS)
    for turns in messages.values():
        assert turns == ["Use exec to run `uname -n`. Reply with only its output."]
    assert not list((env.root / "attempts").glob("*/greeting.json"))


def test_visit_keeps_the_pinned_lines_through_withdrawal(warm_room, monkeypatch):
    settings, messages = warm_room

    def factory(wid, path):
        env = LiveEnvironment(wid, path, settings)

        def boot():
            env._warm_helpers()
            return list(env.bindings)

        def withdraw(asset, origin, helpers, show):
            with closing(Ledger(path)) as ledger:
                revision = ledger.take_back(asset).revision
                rebuild_after(ledger, asset, revision)
            return TakeBackOutcome(revision, "complete", [])

        env.boot = boot
        env.healthy = lambda: True
        env.take_back = withdraw
        env.teardown = lambda: {}
        return env

    with closing(Workshops(settings.config, factory)) as rooms:
        room = rooms._rooms[""]
        helpers = room.boot_result.result(timeout=5)
        assert not room.digest and len(messages) == len(CARDS)
        rooms.create("visitor", "visitor text")
        env = room.env
        origin = rooms.put_picture("visitor", PNG)
        path = f"/p/{origin}"
        allowed = {box: Event() for box, _ in env.bindings.values()}
        reads = {h: {"requests": 0} for h in helpers}

        def approve(box, *args):
            allowed[box].set()
            return Approved(2)

        def make(profile, session, message, timeout):
            helper = profile.name
            box, node = env.bindings[helper]
            assert allowed[box].wait(5)
            job = message.split("Job id: ")[1].split(".")[0]
            template = message.split("Recipe: ")[1].split(".")[0]
            request(
                env.intake,
                "POST",
                f"/intake/{job}",
                201,
                PNG,
                HTTP_X_SANDBOX_ID=node,
                HTTP_X_HELPER_ID=helper,
                HTTP_X_RECIPE_ID=template,
                HTTP_X_PHOTO="present",
                CONTENT_LENGTH=str(len(PNG)),
                CONTENT_TYPE="application/octet-stream",
            )
            reads[helper]["requests"] += 1
            return reply("CARD_READY")

        env.approver.pending = lambda box: [] if allowed[box].is_set() else [shown(path=path)]
        env.approver.approve = approve
        env.gateway.logs = lambda box: f"HTTP:GET log ALLOWED GET https://{env.host}{path}"
        env._counters = lambda asset: {"helpers": reads}
        monkeypatch.setattr(HelperProfile, "agent_turn", make)
        rooms.grant("visitor")
        for draft in drafts(rooms.events("visitor")):
            rooms.approve("visitor", draft)
        rooms.wait_for_jobs("visitor", 10)
        assert room.state == "ready" and room.made == 2 * len(CARDS)
        expected = {t: approved_recipe(t) for t in CARDS}
        expected["globe-v1"]["greeting"] = "Welcome to our street!"
        with closing(Ledger(room.path)) as ledger:
            for template, recipe in expected.items():
                assert json.loads(ledger.pinned_recipe(template, room.digest)) == recipe
        originals = {}
        for job in env.intake.jobs:
            [record] = env.intake.cards(job)
            card = Path(record["path"])
            template = record["recipe_id"]
            originals[int(job.removeprefix("card-"))] = template
            recipe = grant(expected[template], room.digest)
            assert json.loads(card.with_name("manifest.json").read_bytes())["recipe"] == recipe
            assert card.read_bytes() == render(recipe, {room.digest: PNG})
        assert Counter(originals.values()) == dict.fromkeys(CARDS, 2)
        assert rooms.take_back("visitor")["status"] == "complete"
        rows = rooms.receipt("visitor")["rows"]
        assert len(rows) == len(originals) - 1  # One original already left the queue.
        for row in rows:
            assert row["status"] == "passed"
            template = originals[row["old_version_id"]]
            rebuilt = rooms.card("visitor", f"c{row['replacement_version_id']}")
            assert rebuilt == render(expected[template])
