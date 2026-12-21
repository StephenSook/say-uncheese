"""Use the same examples for the host and the sandbox."""

import pytest

from services.renderer_py import greetings, render

GOOD = (
    "Hi there",
    "Hello and welcome home",
    "Imagine snow tonight",
    "Picnic in the spring",
    "Snow, stars and joy!",
    "Hello, far-away friend.",
    "Warm wishes. Come home soon",
    "A " + "b" * 38,
)
BAD = (
    "Hi dear",
    "Enjoy your photographs!",
    "Keep smiling, friend",
    "So cheesy and warm",
    "Picturing you home soon",
    "Killing it this year",
    "Hated to miss you",
    "A " + "b" * 39,
    "Joyeux No\u00ebl",
    "Happy day 2",
    "Let it snow?",
    "Warm\twishes all",
    "Warm wishes\n",
    "-Warm wishes",
    "Christmas",
    "Christmas !",
    "Warm  wishes",
    " Warm wishes",
    "Warm wishes ",
    "Warm wishes!!",
    "Visit tiny-town.org",
    "See WWW.EXAMPLE.COM.",
    "Have a photo-free day",
    "Say CHEESE!",
    "Well, damn.",
    *(
        f"Have a {word} today"
        for word in (
            "photo photos photograph picture pictures pic pics image images portrait selfie "
            "face faces smile smiles cheese camera snapshot hell damn kill die dead death "
            "hate sex drunk"
        ).split()
    ),
)


@pytest.mark.parametrize("text", GOOD)
def test_good_greeting(text):
    from services.renderer_py.greetings import check

    assert check(text) is None


@pytest.mark.parametrize("text", [*BAD, None, 5, []])
def test_bad_greeting_has_a_fix(text):
    from services.renderer_py.greetings import check

    fix = check(text)
    assert isinstance(fix, str) and fix.strip()


def test_only_the_card_line_can_change():
    from services.renderer_py.greetings import is_approved, with_greeting

    for template in render.TEMPLATES:
        bundled = render.approved_recipe(template)
        assert is_approved(bundled)
        changed = {**bundled, "greeting": GOOD[0]}
        if template in render.CARDS:
            assert with_greeting(template, None) == bundled
            assert with_greeting(template, GOOD[0]) == changed
            assert is_approved(changed)
            assert not is_approved({**bundled, "greeting": BAD[0]})
            with pytest.raises(ValueError):
                with_greeting(template, BAD[0])
        else:
            assert not is_approved(changed)
            with pytest.raises(ValueError):
                with_greeting(template, GOOD[0])
    with pytest.raises(ValueError):
        with_greeting("unknown", None)


def test_reject_other_recipe_changes():
    from services.renderer_py.greetings import is_approved

    recipe = render.approved_recipe("globe-v1")
    for changes in (
        {"layout": {**recipe["layout"], "offset": 1}},
        {"layout": {**recipe["layout"], "offset": False}},
        {"fallback": "fir"},
        {"assets": {"photo": render.digest(b"drawing")}},
        {"extra": True},
        {"template": []},
        {"greeting": None},
    ):
        assert not is_approved({**recipe, **changes})
    for bad in (None, [], {}, 1, "globe-v1"):
        assert not is_approved(bad)


def test_the_bundled_line_needs_no_second_check(monkeypatch):
    monkeypatch.setattr(greetings, "check", lambda line: "refused")
    for template in render.CARDS:
        recipe = render.approved_recipe(template)
        assert greetings.with_greeting(template, recipe["greeting"]) == recipe
        with pytest.raises(ValueError, match="refused"):
            greetings.with_greeting(template, "Another line")
