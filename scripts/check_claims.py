"""Wired or cut: every public claim points at code that runs it, and nothing else is claimed.

Two directions:
- claims to code: every WIRED row in CLAIMS.md names files that exist, an evidence string
  found inside them, and a proof (a test file or a command whose paths all exist). A WIRED
  row that fails is an orphan and exits 1.
- surfaces to claims (--all-surfaces, --surface FILE): every term from the Terms table that
  a public surface names must map to at least one WIRED row, and no surface may use a phrase
  from the Never claimed table.

It also checks FACTS.md (every number carries SOURCED, MEASURED, ESTIMATE or NOT VERIFIED;
a MEASURED row that names a JSON file and a pointer must match the value stored there) and
refuses any mock or scripted-helper switch in a deploy config.

usage:
    python3 -I scripts/check_claims.py                  # claims to code, facts, deploy configs
    python3 -I scripts/check_claims.py --all-surfaces   # plus every surface in claims/surfaces.txt
    python3 -I scripts/check_claims.py --surface FILE   # plus one more file (repeatable)
    python3 -I scripts/check_claims.py --root DIR       # check another tree (tests use this)
"""

import json
import re
import sys
from pathlib import Path

STATUSES = {"WIRED", "PLANNED"}
TAGS = {"SOURCED", "MEASURED", "ESTIMATE", "NOT VERIFIED"}
CELL_SEPARATOR = re.compile(r"(?<!\\)\|")
DEPLOY_SKIP = ("deploy/tests/",)
MOCK_SWITCHES = [
    (
        re.compile(r"SAY_UNCHEESE_ENVIRONMENT\s*[=:]\s*[\"']?(?!live\b)[A-Za-z_]+"),
        "the environment switch must be live",
    ),
    (
        re.compile(r"\b[A-Z_]*(?:MOCK|SCRIPTED|FAKE)[A-Z_]*\s*[=:]"),
        "a mock, scripted or fake switch",
    ),
    (
        re.compile(
            r"(?i)\b(?:scripted|mock|fake)[ _-]?(?:helper|environment|api|mode|recipient)s?\b"
        ),
        "a mock, scripted or fake component",
    ),
]


def indexed_table(text: str, heading: str) -> list[tuple[int, list[str]]]:
    """Keep each row's line index so the facts writer can edit the original text."""
    lines = text.splitlines()
    try:
        start = next(i for i, line in enumerate(lines) if line.strip() == f"## {heading}")
    except StopIteration:
        raise SystemExit(f"check_claims: missing section '## {heading}'") from None
    rows = []
    for index, line in enumerate(lines[start + 1 :], start + 1):
        if line.startswith("## "):
            break
        if line.lstrip().startswith("|"):
            # An indented row still renders as a row, so it is checked too.
            # Split on unescaped pipes; "\\|" inside a cell is a literal pipe.
            cells = CELL_SEPARATOR.split(line.strip().strip("|"))
            rows.append((index, [cell.strip().replace("\\|", "|") for cell in cells]))
    if len(rows) < 2:
        raise SystemExit(f"check_claims: section '## {heading}' has no table")
    return rows[2:]


def table(text: str, heading: str) -> list[list[str]]:
    return [row for _, row in indexed_table(text, heading)]


def unticked(cell: str) -> list[str]:
    return [part.strip().strip("`") for part in re.split(r"[;,]", cell) if part.strip()]


def check_claims(root: Path) -> tuple[list[str], dict]:
    problems = []
    text = (root / "CLAIMS.md").read_text(encoding="utf-8")
    claims = {}
    for row in table(text, "Claims"):
        if len(row) != 6:
            problems.append(f"CLAIMS.md row has {len(row)} cells, want 6: {row[:1]}")
            continue
        cid, status, claim, files, evidence, proof = row
        if cid in claims:
            problems.append(f"{cid}: duplicate claim id")
        if status not in STATUSES:
            problems.append(f"{cid}: status '{status}' is not WIRED or PLANNED")
        claims[cid] = status
        if status != "WIRED":
            continue
        paths = unticked(files)
        if not paths:
            problems.append(f"{cid}: a WIRED claim must name its files")
        for path in paths:
            if not (root / path).exists():
                problems.append(f"{cid}: orphan, file {path} does not exist")
        for item in [e for e in evidence.split(";") if e.strip()]:
            if "::" not in item:
                problems.append(f"{cid}: evidence '{item.strip()}' must be path::text")
                continue
            path, needle = (part.strip().strip("`") for part in item.split("::", 1))
            target = root / path
            if not target.is_file():
                problems.append(f"{cid}: orphan, evidence file {path} does not exist")
            elif needle not in target.read_text(encoding="utf-8", errors="replace"):
                problems.append(f"{cid}: orphan, '{needle}' is not in {path}")
        if not evidence.strip():
            problems.append(f"{cid}: a WIRED claim needs at least one path::text evidence")
        proof = proof.strip().strip("`")
        if not proof:
            problems.append(f"{cid}: a WIRED claim needs a proof")
        # A proof is a test file or a command. Every path it names must exist, not only the first,
        # including the value of an --option=path argument. URLs are not paths.
        for token in proof.split():
            value = token.split("=", 1)[1] if "=" in token else token
            if "/" in value and "://" not in value and not (root / value).exists():
                problems.append(f"{cid}: proof {value} does not exist")
    terms = {}
    for row in table(text, "Terms"):
        if len(row) != 2:
            problems.append(f"Terms row has {len(row)} cells, want 2: {row[:1]}")
            continue
        term, ids = row
        terms[term] = unticked(ids)
        for cid in terms[term]:
            if cid not in claims:
                problems.append(f"term {term}: names unknown claim {cid}")
    never = []
    for row in table(text, "Never claimed"):
        if len(row) != 2:
            problems.append(f"Never claimed row has {len(row)} cells, want 2: {row[:1]}")
            continue
        try:
            never.append((re.compile(row[0].strip("`"), re.IGNORECASE), row[1]))
        except re.error as error:
            problems.append(f"Never claimed pattern {row[0]} is not a valid regex: {error}")
    return problems, dict(claims=claims, terms=terms, never=never)


def pointer(data, path: str):
    for part in [p for p in path.split("/") if p]:
        data = data[int(part)] if isinstance(data, list) else data[part]
    return data


def measured_value(data, at: str):
    """One JSON pointer, or `A - B` for the difference of two integer values."""
    if " - " not in at:
        return pointer(data, at)
    left, right = (part.strip() for part in at.split(" - ", 1))
    a, b = pointer(data, left), pointer(data, right)
    if not all(isinstance(x, int) and not isinstance(x, bool) for x in (a, b)):
        raise TypeError(f"{at}: both sides must be integers")
    return a - b


def check_facts(root: Path) -> list[str]:
    problems, _ = read_facts(root, (root / "FACTS.md").read_text(encoding="utf-8"))
    return problems


def read_facts(
    root: Path, text: str, updates: dict[int, str] | None = None
) -> tuple[list[str], int]:
    """Count values read from evidence. Collect corrections by line when writing."""
    problems = []
    measured = 0
    rows = indexed_table(text, "Facts")
    seen = set()
    for index, row in rows:
        if len(row) != 6:
            problems.append(f"FACTS.md row has {len(row)} cells, want 6: {row[:1]}")
            continue
        fid, value, tag, source, at, _note = row
        if fid in seen:
            problems.append(f"{fid}: duplicate fact id")
        seen.add(fid)
        if tag not in TAGS:
            problems.append(f"{fid}: tag '{tag}' is not one of {sorted(TAGS)}")
        if not source:
            problems.append(f"{fid}: every fact needs a source")
        if tag == "MEASURED":
            path = root / source.strip("`")
            if not path.is_file():
                problems.append(f"{fid}: MEASURED source {source} is not a file in the repo")
            elif path.suffix.lower() == ".json" and not at.strip("`").strip():
                problems.append(f"{fid}: missing JSON pointer in at for {source}")
            elif at.strip("`"):
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                    stored = measured_value(data, at.strip("`"))
                except (OSError, ValueError, KeyError, IndexError, TypeError) as error:
                    problems.append(f"{fid}: cannot read {at} in {source}: {error}")
                    continue
                measured += 1
                if str(stored) != value.strip("`"):
                    if updates is None:
                        problems.append(f"{fid}: says {value} but {source} {at} holds {stored}")
                    else:
                        updates[index] = str(stored)
    if not rows:
        problems.append("FACTS.md has no facts")
    return problems, measured


def check_deploy(root: Path) -> list[str]:
    problems, walked = [], 0
    candidates = list((root / "deploy").rglob("*")) if (root / "deploy").is_dir() else []
    for extra in ("netlify.toml",):
        if (root / extra).is_file():
            candidates.append(root / extra)
    candidates += sorted((root / ".github" / "workflows").glob("deploy*.yml"))
    for path in sorted(p for p in candidates if p.is_file()):
        rel = path.relative_to(root).as_posix()
        if rel.startswith(DEPLOY_SKIP):
            continue
        walked += 1
        for number, line in enumerate(
            path.read_text(encoding="utf-8", errors="replace").splitlines(), 1
        ):
            for pattern, why in MOCK_SWITCHES:
                if pattern.search(line):
                    problems.append(f"{rel}:{number}: {why}: {line.strip()[:80]}")
    if walked == 0:
        problems.append("deploy: walked no deploy config (want at least one)")
    return problems


def surface_files(root: Path) -> list[Path]:
    listed = (root / "claims" / "surfaces.txt").read_text(encoding="utf-8").splitlines()
    files = []
    for pattern in (line.strip() for line in listed):
        if pattern and not pattern.startswith("#"):
            files.extend(sorted(p for p in root.glob(pattern) if p.is_file()))
    return files


def check_surface(path: Path, label: str, index: dict) -> list[str]:
    problems = []
    text = path.read_text(encoding="utf-8", errors="replace")
    # A folder name in code, such as `ios/`, says where files are. It claims nothing.
    prose = re.sub(r"`[A-Za-z0-9._/-]+/`", "", text)
    if path.suffix == ".kt":
        # The package line names a folder too. No one reads it on a screen.
        prose = re.sub(r"\Apackage [a-z0-9_.]+\n", "", prose)
    for term, ids in index["terms"].items():
        if re.search(rf"(?<![A-Za-z]){re.escape(term)}(?![A-Za-z])", prose, re.IGNORECASE):
            if not any(index["claims"].get(cid) == "WIRED" for cid in ids):
                problems.append(
                    f"{label}: names '{term}' but no WIRED claim covers it ({', '.join(ids)})"
                )
    for pattern, why in index["never"]:
        for match in pattern.finditer(text):
            problems.append(f"{label}: uses '{match.group(0)}', never claimed: {why}")
    return problems


def main(argv: list[str]) -> int:
    root = Path(argv[argv.index("--root") + 1]) if "--root" in argv else Path.cwd()
    extra = [Path(argv[i + 1]) for i, arg in enumerate(argv) if arg == "--surface"]
    problems, index = check_claims(root)
    problems += check_facts(root)
    problems += check_deploy(root)
    surfaces = []
    if "--all-surfaces" in argv:
        surfaces = surface_files(root)
        if not surfaces:
            problems.append("surfaces: claims/surfaces.txt matched no file (want at least one)")
    for path in surfaces:
        problems += check_surface(path, path.relative_to(root).as_posix(), index)
    for path in extra:
        if not path.is_file():
            problems.append(f"--surface {path}: not a file")
            continue
        problems += check_surface(path, str(path), index)
    wired = sum(1 for status in index["claims"].values() if status == "WIRED")
    print(
        f"check_claims: {len(index['claims'])} claims ({wired} wired), "
        f"{len(surfaces) + len(extra)} surfaces, {len(problems)} problems"
    )
    for problem in problems:
        print(f"  {problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
