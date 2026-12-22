"""Check the published index without importing or running any referenced test."""

import ast
import re
from functools import cache
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
DOC = ROOT / "docs/ACCEPTANCE.md"
TABLES = {
    "A": ("Approve and take-back paths", 26),
    "P": ("Every exit of the picture", 57),
    "S": ("Safety preconditions", 91),
}
HEADER = "| ID | What happens, in plain words | Guard (path::exact text) | Test (path::test name) |"
POLICY = "policy/helper.base.yaml"
ROUTES = "services/api/routes.py"


def _rows(lines, title, errors):
    heading = f"## {title}"
    if lines.count(heading) != 1:
        errors.append(f"{title}: expected one heading")
        return []
    section = iter(lines[lines.index(heading) + 1 :])
    first = next((line for line in section if line.strip()), "")
    if first != HEADER or not re.fullmatch(r"\|(?: *-{3,} *\|){4}", next(section, "")):
        errors.append(f"{title}: missing table header or separator")
        return []
    rows = []
    for line in section:
        if not line.startswith("|"):
            break
        cells = [cell.strip() for cell in line[1:-1].split("|")]
        if not line.endswith("|") or len(cells) != 4 or not all(cells):
            errors.append(f"{title}: malformed row {line}")
        else:
            rows.append(cells)
    return rows


def _items(cell):
    for item in cell.split("; "):
        item = item.removeprefix("`").removesuffix("`")
        path, _, value = item.partition("::")
        yield path, value


def _live(node):
    return any(isinstance(n, ast.Attribute) and n.attr == "live" for n in ast.walk(node))


@cache
def _python_tests(source):
    # The owner script defines its pytest entry in the else branch of a __main__ check.
    # Traverse module/class branches, never local functions or strings containing "def".
    tests = {}

    def scan(body, prefix="", live=False):
        live = live or any(
            isinstance(stmt, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in stmt.targets)
            and _live(stmt.value)
            for stmt in body
        )
        for stmt in body:
            if isinstance(stmt, ast.If):
                scan(stmt.body, prefix, live)
                scan(stmt.orelse, prefix, live)
            elif isinstance(stmt, ast.ClassDef):
                scan(
                    stmt.body,
                    prefix + stmt.name + "::",
                    live or any(map(_live, stmt.decorator_list)),
                )
            elif isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef):
                if stmt.name.startswith("test_"):
                    tests[prefix + stmt.name] = live or any(map(_live, stmt.decorator_list))

    scan(ast.parse(source).body)
    return tests


def _test_problem(path, source, value):
    name = value.removesuffix(" (live)")
    if path.endswith(".py"):
        tests = _python_tests(source)
        if name in tests:
            if tests[name] != (name != value):
                return "incorrect live label"
            return None
    elif path.endswith((".js", ".ts")):
        if any(f"{q}{name}{q}" in source for q in ("'", '"', "`")):
            return None
    else:
        # Native clients and the sealed worker have their own test runners.
        pattern = {
            ".swift": r"^\s*func\s+",
            ".kt": r"^\s*@Test\s+fun\s+",
            ".rs": r"^\s*#\[test\]\s+fn\s+",
        }.get(Path(path).suffix)
        if pattern and re.search(pattern + re.escape(name) + r"\s*\(", source, re.M):
            return None
    return "missing test"


def _coverage(guards):
    # Match whole Route declarations, including aliases, for ApiApp handlers that
    # directly call a consent operation. Matching the last URL segment would miss aliases.
    tree = ast.parse((ROOT / "services/api/app.py").read_text())
    app = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "ApiApp")
    handlers = {
        fn.name
        for fn in app.body
        if isinstance(fn, ast.FunctionDef)
        for call in ast.walk(fn)
        if isinstance(call, ast.Call)
        and ast.unparse(call.func)
        in {"self.service.grant", "self.service.approve", "self.service.take_back"}
    }
    covered = {text for row in guards["A"] for path, text in row if path == ROUTES}
    source = (ROOT / ROUTES).read_text()
    required = {
        ast.get_source_segment(source, call)
        for call in ast.walk(ast.parse(source))
        if isinstance(call, ast.Call)
        and ast.unparse(call.func) == "Route"
        and ast.literal_eval(call.args[2]) in handlers
    }
    assert required, "No consent routes found"
    for declaration in required - covered:
        yield f"A: missing route {declaration}"

    # Each policy permission needs one row binding the endpoint, binary, method and path.
    # A host mentioned elsewhere cannot satisfy a second permission on that host.
    for path in (POLICY, "policy/boundary/no-photo.yaml"):
        policies = yaml.safe_load((ROOT / path).read_text())["network_policies"]
        documented = [
            {text for file, text in row if file == path} for row in guards["P"] + guards["S"]
        ]
        assert policies
        for policy in policies.values():
            for endpoint in policy["endpoints"]:
                fields = {
                    f"{k}: {endpoint[k]}" for k in ("host", "port", "protocol", "enforcement")
                }
                for binary in policy["binaries"]:
                    for rule in endpoint["rules"]:
                        allow = rule["allow"]
                        required = fields | {
                            f"path: {binary['path']}",
                            f"method: {allow['method']}",
                            f"path: {allow['path']}",
                        }
                        if not any(required <= row for row in documented):
                            yield f"P/S: missing {path} permission {sorted(required)}"


def check_tables(document):
    if not document.is_file():
        return [f"Missing {document}"]
    lines = document.read_text(encoding="utf-8").splitlines()
    errors, seen, sources = [], set(), {}
    guards = {prefix: [] for prefix in TABLES}
    for prefix, (title, floor) in TABLES.items():
        rows = _rows(lines, title, errors)
        if len(rows) < floor:
            errors.append(f"{title}: found {len(rows)} rows, need at least {floor}")
        for number, (key, what, guard, test) in enumerate(rows, 1):
            if key in seen:
                errors.append(f"{key}: duplicate ID")
            seen.add(key)
            if key != f"{prefix}{number}":
                errors.append(f"{key}: expected {prefix}{number}")
            if re.search(r"[;\u2013\u2014\u2018\u2019\u201c\u201d]", what):
                errors.append(f"{key}: invalid punctuation")
            row = set(_items(guard))
            guards[prefix].append(row)
            for kind, refs in (("guard", row), ("test", _items(test))):
                for path, value in refs:
                    if path not in sources:
                        file = ROOT / path
                        if Path(path).is_absolute() or not file.resolve().is_relative_to(ROOT):
                            errors.append(f"{key}: invalid {kind} path {path}")
                            continue
                        try:
                            sources[path] = file.read_text(encoding="utf-8")
                        except (OSError, UnicodeError) as error:
                            errors.append(f"{key}: unreadable {kind} {path}: {error}")
                            continue
                    source = sources[path]
                    if not value.strip():
                        errors.append(f"{key}: empty {kind} in {path}")
                    elif kind == "guard":
                        if value not in source:
                            errors.append(f"{key}: missing guard {path}::{value}")
                    elif problem := _test_problem(path, source, value):
                        errors.append(f"{key}: {problem} {path}::{value}")
    return errors + list(_coverage(guards))


def test_acceptance_tables():
    errors = check_tables(DOC)
    assert not errors, "\n".join(errors)


def test_broken_references_are_reported_together(tmp_path):
    copy = tmp_path / DOC.name
    text = DOC.read_text()
    first = next(line for line in text.splitlines() if line.startswith("| A1 |"))
    _, _, _, guard, test, _ = first.split("|")
    broken = first.replace(guard, guard.replace("::", "::BROKEN_", 1))
    broken = broken.replace(test, test.replace("::", "::test_missing_", 1))
    copy.write_text(text.replace(first, broken, 1))
    errors = check_tables(copy)
    assert any("A1: missing guard" in message for message in errors)
    assert any("A1: missing test" in message for message in errors)


@pytest.mark.parametrize("prefix", TABLES)
def test_last_row_is_required(tmp_path, prefix):
    title, floor = TABLES[prefix]
    copy = tmp_path / DOC.name
    lines = DOC.read_text().splitlines()
    copy.write_text(
        "\n".join(line for line in lines if not line.startswith(f"| {prefix}{floor} |"))
    )
    assert any(f"{title}: found {floor - 1} rows" in error for error in check_tables(copy))


def test_coverage_is_independent_of_row_counts(tmp_path):
    copy = tmp_path / DOC.name
    text = DOC.read_text()
    # Both replacements still occur in the cited files.
    text = text.replace('"/approve", "_approve"', '"/grant", "_grant"', 1)
    text = text.replace("helper.base.yaml::method: POST", "helper.base.yaml::method: GET", 1)
    copy.write_text(text)
    errors = check_tables(copy)
    assert len(errors) == 2, errors
    assert any("missing route" in e and "/approve" in e for e in errors)
    assert any("missing policy/helper.base.yaml" in e and "POST" in e for e in errors)


def test_class_scope_and_live_labels():
    source = """
class TestRoom:
    @pytest.mark.live
    async def test_send(self): pass

def test_local(): pass
"""
    assert _test_problem("example.py", source, "TestRoom::test_send (live)") is None
    assert _test_problem("example.py", source, "TestRoom::test_send")
    assert _test_problem("example.py", source, "test_send (live)")
    assert _test_problem("example.py", source, "TestRoom::test_local")
    assert _test_problem("example.py", source, "test_local (live)")
