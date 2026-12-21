"""Every local link in a public document must lead to a file in this repo."""

import re
from pathlib import Path

ROOT = Path(__file__).parents[2]
_LINK = re.compile(r"\]\(([^)\s]+)\)|(?:src|href)=\"([^\"]+)\"")
_FENCE = re.compile(r"^```.*?^```", re.M | re.S)


def broken(root: Path, names: list[str]) -> tuple[int, list[str]]:
    """Count the local links and list those that lead nowhere."""
    seen, bad = 0, []
    for name in names:
        page = root / name
        for match in _LINK.finditer(_FENCE.sub("", page.read_text())):
            target = (match[1] or match[2]).split("#")[0]
            if not target or re.match(r"[a-z]+:", target):
                continue
            seen += 1
            path = (page.parent / target).resolve()
            if not path.is_relative_to(root.resolve()) or not path.exists():
                bad.append(f"{name}: {target}")
    return seen, bad


def test_a_missing_file_is_reported(tmp_path):
    (tmp_path / "here.md").write_text("x")
    (tmp_path / "page.md").write_text(
        "[a](here.md) [b](gone.md#part) [c](https://example.org) [d](#top)\n"
        '<img src="gone.png">\n```\n[e](in-code.md)\n```\n[f](../outside.md)\n'
    )
    assert broken(tmp_path, ["page.md"]) == (
        4,
        ["page.md: gone.md", "page.md: gone.png", "page.md: ../outside.md"],
    )


def test_public_documents_have_no_broken_links():
    names = ["README.md", "CLAIMS.md", "FACTS.md", "deploy/README.md"]
    names += sorted(str(p.relative_to(ROOT)) for p in (ROOT / "docs").glob("*.md"))
    seen, bad = broken(ROOT, names)
    assert len(names) >= 10 and seen >= 30, "the check read too little"
    assert bad == []
