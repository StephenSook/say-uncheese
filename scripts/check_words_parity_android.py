"""Check shared component words and keep screen copy in Words.kt."""

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STRING = r'"(?:\\.|[^"\\])*"'
LEX = re.compile(r'""".*?"""|' + STRING + r"|//[^\n]*|/\*.*?\*/", re.S)


def uncomment(text):
    return LEX.sub(lambda m: m[0] if m[0].startswith('"') else " ", text)


def web_words(text):
    body = uncomment(text).split("export const words", 1)[1].split("=", 1)[1]
    body = re.sub(r"\s*as const\s*;?\s*$", "", body)
    body = re.sub(r"([,{]\s*)(\w+)\s*:", r'\1"\2":', body)
    body = re.sub(r",\s*}", "}", body)

    def unique(items):
        if len(dict(items)) != len(items):
            raise ValueError("duplicate web key")
        return dict(items)

    groups = json.loads(body, object_pairs_hook=unique)
    if not groups or not all(isinstance(group, dict) and group for group in groups.values()):
        raise ValueError("expected nonempty groups in words.ts")
    groups.pop("judge", None)  # Only the web app shows the saved run.
    return {f"{g}.{k}": v for g, fields in groups.items() for k, v in fields.items()}


def native_words(text):
    result = {}
    for group, fields in re.findall(r"object\s+(\w+)\s*\{([^{}]*)}", uncomment(text)):
        for name, value in re.findall(r"const\s+val\s+(\w+)\s*=\s*(" + STRING + ")", fields):
            key = f"{group}.{name}"
            if key in result:
                raise ValueError(f"duplicate native key {key}")
            result[key] = json.loads(value)
    return result


def literals(path):
    text = uncomment(path.read_text())
    for match in LEX.finditer(text):
        raw = match[0]
        if raw.startswith('"""'):
            value = raw[3:-3]
        else:
            value = json.loads(raw)
        before = text[: match.start()].rstrip()
        after = text[match.end() :].lstrip()
        # The UI also compares wire states, reads PNG chunks and draws vector paths.
        if before.endswith(("==", "!=")) or after.startswith("->"):
            continue
        # Allow grouped when labels only if the list ends at a branch arrow.
        if re.match(r"(?:,\s*" + STRING + r"\s*)+->", after):
            continue
        if value == "text/plain" and before.endswith("type ="):
            continue
        if path.name == "OwnerStore.kt" and (
            (value == "AndroidKeyStore" and before.endswith("KeyStore.getInstance("))
            or (value == "AES/GCM/NoPadding" and before.endswith("Cipher.getInstance("))
        ):
            continue
        if re.fullmatch(r"M[0-9][0-9A-Za-z .,-]+", value) and path.stem in {
            "WallScreen",
            "VerdictStamp",
            "SnowButton",
            "RebuildSweep",
        }:
            continue
        rest = re.sub(r"\$(?:\{[^{}]*}|\w+)", "", value)
        if rest.strip(" ,.\n"):
            yield f"{path.name}:{text.count(chr(10), 0, match.start()) + 1}: move copy to Words.kt"


def check(root, source):
    base = root / "android/app/src/main/java/app/sayuncheese/android"
    words = base / "ui/Words.kt"
    expected = web_words(source.read_text())
    actual = native_words(words.read_text())
    screens = sorted(
        p
        for p in base.rglob("*.kt")
        if p != words and p.relative_to(base).parts[0] not in {"api", "design"}
    )
    if not screens or not expected:
        raise ValueError("no screens or words checked")
    errors = [f"missing or changed: {k}" for k, v in expected.items() if actual.get(k) != v]
    # The shell and the native approval dialog have no web component keys.
    for key in actual.keys() - expected.keys():
        if not key.startswith(("app.", "approve.")):
            errors.append(f"unexpected component word: {key}")
    for screen in screens:
        errors.extend(literals(screen))
    if errors:
        raise ValueError("\n".join(errors))
    print(f"{len(expected)} shared words match, {len(screens)} Kotlin files checked")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--web-words", type=Path)
    args = parser.parse_args()
    try:
        check(args.root, args.web_words or args.root / "web/src/c/words.ts")
    except (OSError, ValueError, IndexError) as exc:
        print(exc, file=sys.stderr)
        sys.exit(1)
