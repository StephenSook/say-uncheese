"""Allow one checked line on a clean card design."""

import re

from .render import CARDS, approved_recipe, validate

# Whole words, and stems that refuse every form (photographs, smiling, cheesy).
PICTURE_WORDS = (
    "pic pics image images imaged imaging face faces faced shot shots lens snap snaps snapped"
).split()
PICTURE_STEMS = ("photo", "pictur", "portrait", "selfie", "smil", "chees", "camera", "snapshot")
REFUSED = (
    "hell damn damned kill kills killed killing killer die dies died dying dead death deaths "
    "hate hates hated hating sex sexy drunk"
).split()


def check(text: str) -> str | None:
    if not isinstance(text, str) or not 8 <= len(text) <= 40:
        return "Use 8 to 40 characters."
    if not re.fullmatch(r"[A-Za-z ,.!-]+", text):
        return "Use English letters, spaces and only , . ! - for punctuation."
    if text != text.strip() or "  " in text:
        return "Use single spaces between words and none at either end."
    if not text[0].isalpha():
        return "Start with a letter."
    if text.count("!") > 1:
        return "Use at most one exclamation mark."
    if re.search(r"[a-z]\.[a-z]{2,}", text.lower()):
        return "Leave out web addresses."
    if not re.search(r" [,.!-]*[A-Za-z]", text):
        return "Write at least two words."
    words = re.findall(r"[a-z]+", text.lower())
    if any(word in PICTURE_WORDS or word.startswith(PICTURE_STEMS) for word in words):
        return "Write a wish that does not mention the picture."
    if any(word in REFUSED for word in words):
        return "Choose kinder words."
    return None


def with_greeting(template: str, greeting: str | None) -> dict:
    if template not in CARDS:
        raise ValueError("Choose a card design.")
    recipe = approved_recipe(template)
    if greeting is not None and greeting != recipe["greeting"]:
        if fix := check(greeting):
            raise ValueError(fix)
        recipe["greeting"] = greeting
    return recipe


def is_approved(recipe: object) -> bool:
    try:
        validate(recipe)
    except ValueError:
        return False
    template = recipe["template"]
    bundled = approved_recipe(template)
    if recipe == bundled:
        return True
    return (
        template in CARDS
        and check(recipe["greeting"]) is None
        and recipe == {**bundled, "greeting": recipe["greeting"]}
    )
