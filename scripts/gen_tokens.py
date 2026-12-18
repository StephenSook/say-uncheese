"""Check the shared design tokens."""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DESIGN = ROOT / "design"


def validate(data):
    rules = data["rules"]
    light = rules["focus"]["light"]
    colors = [
        rules["fillText"],
        *rules["fills"],
        *rules["lightTextOnlyOn"],
        *rules["lightText"],
        *rules["paperText"],
        rules["outline"]["color"],
        light["color"],
        light["offsetColor"],
        rules["focus"]["night-spruce"]["color"],
    ]
    for name in colors:
        if name not in data["palette"]:
            raise ValueError(f"unknown color {name}")
    for name, time in data["durations"].items():
        if not 0 <= time["reduced"] <= time["ms"]:
            raise ValueError(f"invalid duration {name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.parse_args()
    try:
        data = json.loads((DESIGN / "tokens.json").read_text(encoding="utf-8"))
        validate(data)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"design/tokens.json: {error}", file=sys.stderr)
        return 1
    print("design/tokens.json OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
