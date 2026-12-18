"""Keep test imports out of every service, including files new to this checkout."""

import ast
from pathlib import Path


def imports_tests(tree):
    loaders = {"__import__", "import_module"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(alias.name.split(".")[0] == "tests" for alias in node.names):
                return True
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "").split(".")[0] == "tests":
                return True
            if node.module == "importlib":
                loaders.update(
                    a.asname for a in node.names if a.name == "import_module" and a.asname
                )

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (
            isinstance(func, ast.Attribute)
            and func.attr == "import_module"
            or isinstance(func, ast.Name)
            and func.id in loaders
        ):
            continue
        name = (
            node.args[0]
            if node.args
            else next((kw.value for kw in node.keywords if kw.arg == "name"), None)
        )
        if (
            isinstance(name, ast.Constant)
            and isinstance(name.value, str)
            and name.value.startswith("tests")
        ):
            return True
    return False


def violations(root):
    files = sorted(root.rglob("*.py"))
    assert files, root
    return [p for p in files if imports_tests(ast.parse(p.read_bytes(), filename=str(p)))]


def test_product_does_not_reference_doubles():
    root = Path(__file__).resolve().parents[2] / "services"
    assert (root / "workshop" / "service.py").is_file()
    assert not violations(root)


def test_boundary_detects_untracked_imports(tmp_path):
    root = tmp_path / "services"
    nested = root / "api"
    nested.mkdir(parents=True)
    (root / "ok.py").write_text('import testsupport\n# import tests\ntext = "tests.api"')
    assert not violations(root)
    planted = nested / "planted.py"
    for source in [
        "import os, tests",
        "import tests.api as api",
        "from tests import workshop",
        "from tests.workshop import doubles",
        'importlib.import_module("tests.workshop")',
        'import importlib as lib\nlib.import_module(name="tests")',
        'from importlib import import_module as load\nload("tests.api")',
        '__import__("tests")',
    ]:
        planted.write_text(source)
        assert violations(root) == [planted], source


def test_production_scan_includes_siblings(tmp_path, monkeypatch):
    import pytest

    # Exercise the same root selection as the real product test.
    monkeypatch.setitem(globals(), "__file__", str(tmp_path / "tests/workshop/test_boundary.py"))
    service = tmp_path / "services/workshop/service.py"
    service.parent.mkdir(parents=True)
    service.touch()
    test_product_does_not_reference_doubles()
    planted = tmp_path / "services/api/planted.py"
    planted.parent.mkdir()
    planted.write_text("from tests.workshop import doubles")
    with pytest.raises(AssertionError, match="planted.py"):
        test_product_does_not_reference_doubles()
