import json
import re
from pathlib import Path


def test_reserved_picture_references():
    root = Path(__file__).parent / "fixtures"
    files = [p for p in root.rglob("*") if p.is_file() and p.suffix != ".md"]
    text = "\n".join(p.read_text() for p in files)
    asset = "fixture_" + "0" * 24
    assert set(re.findall(r"/p/([\w-]+)", text)) == {asset}, "Unexpected picture path"
    assert json.loads((root / "job.json").read_text())["asset_id"] == asset
    assert set(re.findall(r"pictures\.[\w.-]+", text)) == {"pictures.example.test"}
    assert set(re.findall(r"allow_pictures_(\w+?)__get_", text)) == {"example_test"}
