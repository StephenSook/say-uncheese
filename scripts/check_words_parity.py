"""Check shared copy and the motion sources used by the SwiftUI components."""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "ios/SayUncheese"
WEB = "web/src/c/words.ts"

# Names of the generated values used by each component. Check the source too:
# swapping in today's literal value would pass a numerical XCTest.
TIMINGS = {
    "VerdictStamp": "press",
    "Sticker": "stickerOn peelOff",
    "RebuildSweep": "rebuildWave rebuildHold rebuildReveal rebuildStagger",
    "CardWall": "Verdict.press(reduced)",
    "ReceiptView": "counterRoll counterStagger",
    "HoldButton": "holdConfirm WebTiming.confirmWindow",
    "HoldState": "holdConfirm WebTiming.tapLimit WebTiming.confirmWindow",
    "BoilMark": "marksBoil drawIn",
    "PostmarkLoader": "counterRoll WebTiming.loaderStall",
    "IntroView": "introDive introPageEntrance revealOpacity WebTiming.introSafety",
    "SnowButton": "press fillRise fillFall fillLabelDelay WebTiming.icicleGrowMin "
    "WebTiming.icicleGrowMax WebTiming.icicleRestMin WebTiming.icicleRestMax",
    "PillBar": "headerPill",
}


def parse(source, swift):
    group = None
    entries = {}
    heading = r"enum (\w+) \{" if swift else r"(\w+): \{"
    item = r"static let (\w+) = " if swift else r"(\w+): "
    for raw in source.splitlines():
        line = raw.strip()
        if not line or line.startswith("//"):
            continue
        if line in {"enum Words {", "export const words = {", "} as const;"}:
            continue
        if line in {"}", "},"}:
            group = None
            continue
        if match := re.fullmatch(heading, line):
            group = match[1]
            continue
        if group == "native" and swift:
            continue
        if group and (match := re.fullmatch(item + r'("(?:[^"\\]|\\.)*"),?', line)):
            key = group + "." + match[1]
            if key in entries:
                raise ValueError(f"Duplicate key {key}")
            entries[key] = json.loads(match[2])
        else:
            raise ValueError(f"Unrecognized words entry: {line}")
    if not entries:
        raise ValueError("Empty words file")
    return entries


def compare(web, native):
    expected, actual = parse(web, False), parse(native, True)
    return [
        f"Copy mismatch: {key}"
        for key in sorted(expected.keys() | actual.keys())
        if expected.get(key) != actual.get(key)
    ]


# Exclude resource identifiers and model comparisons, never UI labels.
RESOURCE = re.compile(
    r"(?:systemName: |\.custom\(|\.named\(|SceneStorage\(|coordinateSpace\(name: |"
    r'forInfoDictionaryKey: |withExtension: )"[^"]+"'
)
LITERAL = re.compile(r'"(?:[^"\\]|\\.)*"')


def screen_errors(name, text):
    issues = []
    for n, raw in enumerate(text.splitlines(), 1):
        line = RESOURCE.sub("", raw.split("//", 1)[0])
        line = re.sub(r'case (?:"[^"]+"(?:, )?)+:', "", line)
        line = re.sub(r'== "[^"]+"', "", line)
        if "static let fonts =" in line or "].contains(kind)" in line:
            continue
        for match in LITERAL.finditer(line):
            literal = match[0][1:-1]
            if literal in ("", " ", ".", "_", r"\n", r"\($0.label): \($0.value)"):
                continue
            issues.append(f"{name}:{n}: move display copy to Words.swift")
    return issues


def timing_errors(name, text):
    errors = []
    source = re.sub(r"//[^\n]*", "", text)
    for key in TIMINGS.get(Path(name).stem, "").split():
        token = key if "." in key else "Tokens.Duration." + key
        # Also catch a literal in a second use (for example the clock and its stop time).
        repeated = {
            "ReceiptView": {"counterRoll", "counterStagger"},
            "IntroView": {"introDive"},
            "BoilMark": {"marksBoil"},
            "SnowButton": {"fillFall"},
            "HoldState": {"holdConfirm"},
        }
        minimum = 2 if key in repeated.get(Path(name).stem, set()) else 1
        if source.count(token) < minimum:
            errors.append(f"{name}: missing {token}")
    typed = (
        r"(?:duration:\s*|minimumInterval:\s*|\.(?:seconds|milliseconds|delay)\(\s*|"
        r"\.ease\w+\(\s*|\b(?:duration|delay|timeout|press|fade|entrance|safety)\s*=\s*)\d"
    )
    if re.search(typed, source) or ".timingCurve(" in source:
        errors.append(f"{name}: use a generated duration or curve")
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--web-ref", help="Read the web file from this local Git revision")
    args = parser.parse_args()
    if not args.web_ref and not (ROOT / "web/src/c").exists():
        # The isolated iOS branch predates the component merge.
        args.web_ref = "fc808d7d453b775116967ae31d3e97e22b51ec5f"
        print(f"Using local web revision {args.web_ref}", file=sys.stderr)
    web = (
        subprocess.check_output(["git", "show", f"{args.web_ref}:{WEB}"], cwd=ROOT, text=True)
        if args.web_ref
        else (ROOT / WEB).read_text()
    )
    errors = compare(web, (APP / "Words.swift").read_text())
    command = [sys.executable, "-I", "-B", str(ROOT / "ios/gen_web_timing.py"), "--check"]
    if args.web_ref:
        command.extend(["--web-ref", args.web_ref])
    subprocess.run(command, check=True)
    paths = [
        APP / "App.swift",
        *(APP / "Screens").rglob("*.swift"),
        *(APP / "Design").rglob("*.swift"),
    ]
    for path in paths:
        if path.name in {"Tokens.swift", "WebTiming.swift"}:
            continue
        text = path.read_text()
        errors.extend(screen_errors(path.name, text))
        errors.extend(timing_errors(path.name, text))
    for missing in TIMINGS.keys() - {p.stem for p in paths}:
        errors.append(f"Missing {missing}.swift")
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    print(f"{len(parse(web, False))} shared words match, {len(TIMINGS)} motion sources checked")
    return 0


if __name__ == "__main__":
    sys.exit(main())
