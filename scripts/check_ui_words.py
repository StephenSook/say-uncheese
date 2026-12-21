"""Check the small words.ts grammar and direct writes to visible text."""

import re
import sys
from pathlib import Path

COMPONENTS = Path(__file__).resolve().parents[1] / "web/src/c"
SCREENS = {"wall", "stamp", "hold", "receipt", "loader", "draw", "common", "judge"}
BANNED = re.compile(
    r"[\u2013\u2014\u2018\u2019\u201c\u201d]|\b(simply|easily|seamless|leverage|robust)\b",
    re.I,
)
INLINE = re.compile(
    r"""(?:\b(?:textContent|ariaLabel|title|innerText)\s*\+?=|"""
    r"""\bsetAttribute\s*\(\s*["'`]aria-label["'`]\s*,)\s*(["'`])(?!\1)"""
)


def check_words(source):
    offset = 0

    def take(pattern):
        nonlocal offset
        match = re.compile(r"\s*" + pattern).match(source, offset)
        if not match:
            raise ValueError(f"cannot parse words.ts near character {offset}")
        offset = match.end()
        return match

    def key(seen):
        name = take(r"([a-zA-Z_]\w*)\s*:")[1]
        if name in seen:
            raise ValueError(f"duplicate key {name}")
        seen.add(name)
        return name

    def label(field):
        value = take(r'"([^"\\\r\n]*)"\s*,')[1]
        if BANNED.search(value):
            raise ValueError(f"{field}: banned text")
        return value

    take(r"export\s+const\s+words\s*=\s*\{")
    screens = set()
    layers = set()
    for _ in SCREENS:
        screen = key(screens)
        take(r"\{")
        fields = set()
        while not source[offset:].lstrip().startswith("}"):
            name = key(fields)
            if screen == "judge" and name == "layers":
                take(r"\{")
                while not source[offset:].lstrip().startswith("}"):
                    layer = key(layers)
                    if not 1 <= len(label(f"judge.layers.{layer}").split()) <= 3:
                        raise ValueError(f"judge.layers.{layer}: label must have 1 to 3 words")
                take(r"\}\s*,")
                continue
            value = label(f"{screen}.{name}")
            sentence = screen == "judge" and name in (
                "request",
                "cards",
                "cut",
                "control",
                "limitSent",
                "limitLoaded",
                "limitUnproven",
                "limitTested",
            )
            if name in ("guide", "busy") or sentence:
                if not 1 <= len(value) <= 90:
                    raise ValueError(f"{screen}.{name}: guide must have 1 to 90 characters")
            # A card here is never really mailed, so "(demo)" may follow any label.
            elif not 1 <= len(value.removesuffix(" (demo)").split()) <= 3:
                raise ValueError(f"{screen}.{name}: label must have 1 to 3 words")
        if not fields:
            raise ValueError(f"empty screen {screen}")
        take(r"\}\s*,")
    take(r"\}\s+as\s+const;\s*\Z")
    if screens != SCREENS:
        raise ValueError(f"missing screens: {SCREENS - screens}")
    return layers


def main():
    try:
        check_words((COMPONENTS / "words.ts").read_text(encoding="utf-8"))
        count = 0
        sources = [*COMPONENTS.glob("*.ts"), *COMPONENTS.with_name("judge").glob("*.ts")]
        for path in sorted(sources):
            if path.name == "words.ts" or path.name.endswith(".test.ts"):
                continue
            count += 1
            source = path.read_text(encoding="utf-8")
            match = INLINE.search(source)
            if match:
                line = source.count("\n", 0, match.start()) + 1
                raise ValueError(f"{path.name}:{line}: inline text, use words.ts")
        if not count:
            raise ValueError("no component files")
    except (ValueError, OSError) as error:
        print(error, file=sys.stderr)
        return 1
    print(f"UI words OK, {count} component files checked")
    return 0


if __name__ == "__main__":
    sys.exit(main())
