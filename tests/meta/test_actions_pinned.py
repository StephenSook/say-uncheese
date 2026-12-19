"""Check action references and runner labels before the workflows change."""

import re
from pathlib import Path

import yaml

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github/workflows"
ALLOWED_RUNNERS = {
    "ios": (
        "xcode-27",
        "iOS simulator tests need macOS; standard size is free on public repositories",
    ),
}


def problems(text):
    errors = []
    jobs = yaml.safe_load(text)["jobs"]
    if not jobs:
        return ["no jobs"]
    for name, job in jobs.items():
        expected = ALLOWED_RUNNERS.get(name, ("ubuntu-24.04", ""))[0]
        if job.get("runs-on") != expected:
            errors.append(f"{name}: wrong runner")

    # Use node positions to check the comment without matching shell script text.
    def visit(node):
        if isinstance(node, yaml.SequenceNode):
            for child in node.value:
                visit(child)
        elif isinstance(node, yaml.MappingNode):
            for key, value in node.value:
                if key.value == "uses":
                    end = value.end_mark.index
                    comment = text[end:].partition("\n")[0]
                    if not (
                        isinstance(value, yaml.ScalarNode)
                        and re.fullmatch(r"[^@\s]+@[a-fA-F0-9]{40}", value.value)
                        and re.fullmatch(r"\s+# v\d+\.\d+\.\d+\s*", comment)
                    ):
                        errors.append(f"line {key.start_mark.line + 1}: unpinned action")
                visit(value)

    visit(yaml.compose(text, Loader=yaml.SafeLoader))
    return errors


def test_pins_and_runners():
    files = [*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")]
    assert files
    for path in files:
        assert not (errors := problems(path.read_text())), (path.name, errors)


def test_action_control():
    workflow = "jobs:\n  build:\n    runs-on: ubuntu-24.04\n    steps:\n      - uses: a/b@"
    pin = "a" * 40 + " # v1.2.3"
    assert problems(workflow + pin) == []
    assert problems(workflow + "main") == ["line 5: unpinned action"]
    assert problems(workflow + pin.split()[0]) == ["line 5: unpinned action"]


def test_runner_control():
    assert problems("jobs: {ios: {runs-on: xcode-27}}") == []
    assert problems("jobs: {build: {runs-on: ubuntu-latest}}") == ["build: wrong runner"]
    assert problems("jobs: {build: {runs-on: xcode-27}}") == ["build: wrong runner"]
