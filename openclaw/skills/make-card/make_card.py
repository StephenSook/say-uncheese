"""Ask the fixed worker to build one card."""

import json
import re
import subprocess
import sys

WORKER = "/usr/local/libexec/say-uncheese/card-worker"
# The worker saves its byte counts here. The host clears the file before each job.
STATE = "/sandbox/workspace/say-uncheese-{}.json"
RECIPES = ("globe-v1", "foil-v1", "post-v1", "envelope-v1", "tag-v1")
USAGE = "Use only --job <job_id> and --recipe <recipe_id>, once each."


def refuse(field, fix):
    print(f"Invalid field {field!r}. {fix}", file=sys.stderr)
    return 2


def stopped_partway(job):
    """Whether this job was once given its picture and never got all of it.

    Even zero bytes count: the host announced a size only after access was granted.
    This is guidance for the helper, not a control.
    """
    try:
        with open(STATE.format(job), encoding="utf-8") as file:
            counts = json.load(file)
        received, declared = counts["picture_bytes_received"], counts["picture_bytes_declared"]
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return type(received) is type(declared) is int and 0 <= received < declared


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
    word, code = result.stdout.strip(), result.returncode
    if word == "NO_ACCESS" and stopped_partway(job):
        # This job had access and lost it. NO_ACCESS would send the helper to ask again.
        word, code = "CUT", 8
    print(word)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
