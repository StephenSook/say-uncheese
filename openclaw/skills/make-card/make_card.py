"""Ask the fixed worker to build one card."""

import re
import subprocess
import sys

WORKER = "/usr/local/libexec/say-uncheese/card-worker"
RECIPES = ("globe-v1", "foil-v1", "post-v1", "envelope-v1", "tag-v1")
USAGE = "Use only --job <job_id> and --recipe <recipe_id>, once each."


def refuse(field, fix):
    print(f"Invalid field {field!r}. {fix}", file=sys.stderr)
    return 2


def main(args):
    fields = {}
    for index, arg in enumerate(args):
        if arg.startswith("-") and arg not in ("--job", "--recipe"):
            return refuse(arg.partition("=")[0], USAGE)
        if index % 2 == 0:
            if arg not in ("--job", "--recipe"):
                return refuse("extra argument", USAGE)
            if arg in fields or index + 1 == len(args):
                return refuse(arg, USAGE)
            fields[arg] = args[index + 1]

    job = fields.get("--job", "")
    recipe = fields.get("--recipe", "")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{2,62}", job):
        return refuse(
            "--job",
            "Use 3 to 63 lowercase letters, digits or hyphens. Start with a letter or digit.",
        )
    if recipe not in RECIPES:
        return refuse("--recipe", "Choose one of " + ", ".join(RECIPES) + ".")

    try:
        for _ in range(2):
            result = subprocess.run(
                [WORKER, job, recipe], capture_output=True, text=True, check=False, timeout=120
            )
            # NO_PLAN happens before the worker reads a picture or posts a card.
            if result.returncode != 5 or result.stdout.strip() != "NO_PLAN":
                break
    except FileNotFoundError:
        print("WORKER_MISSING")
        return 127
    except (OSError, subprocess.TimeoutExpired):
        result = None
    if result is None or result.returncode < 0 or not result.stdout.strip():
        print("WORKER_FAILED")
        return 1
    print(result.stdout.strip())
    return result.returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
