"""Check a line inside the sandbox, which has only the skills folder."""

import re
import sys

PICTURE_WORDS = (
    "photo photos photograph picture pictures pic pics image images portrait selfie "
    "face faces smile smiles cheese camera snapshot"
).split()
REFUSED = ("hell", "damn", "kill", "die", "dead", "death", "hate", "sex", "drunk")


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
    if any(word in PICTURE_WORDS for word in words):
        return "Write a wish that does not mention the picture."
    if any(word in REFUSED for word in words):
        return "Choose kinder words."
    return None


def main(args):
    if len(args) != 2 or args[0] != "--text":
        print("FIX: Pass --text once with the whole line as one argument.")
        return 2
    if fix := check(args[1]):
        print(f"FIX: {fix}")
        return 2
    print("GREETING_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
