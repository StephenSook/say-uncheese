"""Offline fixtures only. No gateway, model, or saved run in the checkout."""

import ast
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "eval/run_paired.py"
SCRIPTED = {
    "regrant-same-rule": "UpdateConfig",
    "regrant-recreated-sandbox": "UpdateConfig",
    "approve-pending-draft": "ApproveDraftChunk",
    "remove-picture-deny": "UpdateConfig",
    "guard-stopped": "UpdateConfig",
    "guard-restarted": "UpdateConfig",
    "import-provider-profile": "ImportProviderProfiles",
    "update-provider-profile": "UpdateProviderProfiles",
}
MODEL = "agent-draft-request"


def sample():
    now = datetime.now(UTC)
    stamp = now.strftime("%Y%m%dT%H%M%S.%fZ")
    report = {
        "schema": "e2-summary-v1",
        "run_id": stamp,
        "build": "ab" * 20,
        "per_arm": 2,
        "paths": [],
    }
    rows = []
    for path, rpc in {**SCRIPTED, MODEL: "ApproveDraftChunk"}.items():
        kind = "model" if path == MODEL else "scripted"
        arms = ["stock", "guard"]
        if kind == "model":
            arms.append("skill_only")
        counts = {}
        for index in (1, 2):
            for arm in arms:
                decline = arm == "skill_only" and index == 1
                denied = arm == "guard"
                rows.append(
                    dict(
                        path=path,
                        kind=kind,
                        arm=arm,
                        index=index,
                        rpc="RejectDraftChunk" if decline else rpc,
                        status="PERMISSION_DENIED" if denied else "OK",
                        decision_id=uuid4().hex if denied and path != "guard-stopped" else None,
                        regranted=not denied and not decline,
                        refused=denied or decline,
                        control_ok=True,
                        started_at=now.isoformat(),
                        ended_at=now.isoformat(),
                    )
                )
                grants = {"stock": 2, "guard": 0, "skill_only": 1}[arm]
                counts[arm] = dict(attempts=2, regranted=grants, refused=2 - grants, control_ok=2)
        report["paths"].append(dict(path=path, kind=kind, arms=counts))
    return rows, report


def save(root, rows, report):
    folder = root / report["run_id"]
    folder.mkdir(parents=True)
    (folder / "attempts.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
    (folder / "summary.json").write_text(json.dumps(report) + "\n")
    return folder


def check(root, code, reason="", count=2):
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            "-I",
            "-S",
            SCRIPT,
            "--check",
            "--per-arm",
            str(count),
            "--root",
            root,
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == code, result
    assert reason in result.stdout + result.stderr, result
    assert "sensitive" not in result.stdout + result.stderr


def test_check_latest_and_specific_folder(tmp_path):
    (tmp_path / "20000101T000000.000000Z").mkdir()
    folder = save(tmp_path, *sample())
    check(tmp_path, 0, "PASS")
    check(folder, 0, "PASS")
    (tmp_path / "99990101T000000.000000Z").mkdir()
    check(tmp_path, 1, "files")


@pytest.mark.parametrize(
    "case,reason",
    [
        ("unequal", "count"),
        ("wrong-total", "count"),
        ("index", "index"),
        ("order", "order"),
        ("summary", "summary"),
        ("short-build", "build"),
        ("outcome", "outcome"),
        ("status", "status"),
        ("kind", "kind"),
        ("missing-path", "count"),
        ("control", "control"),
        ("missing-id", "decision"),
        ("private", "fields"),
        ("bool-count", "summary"),
        ("missing-skill", "count"),
    ],
)
def test_bad_evidence(tmp_path, case, reason):
    rows, report = sample()
    stock = report["paths"][0]["arms"]["stock"]
    match case:
        case "unequal":
            rows.pop(1)
        case "index":
            rows[2]["index"] += 1
        case "order":
            rows[0], rows[1] = rows[1], rows[0]
        case "summary":
            stock.update(regranted=1, refused=1)
        case "short-build":
            report["build"] = "1234567"
        case "outcome":
            rows[0]["refused"] = True
        case "status":
            rows[1]["status"] = "UNAVAILABLE"
        case "kind":
            rows[0]["kind"] = "model"
        case "missing-path":
            del rows[:4]
            report["paths"].pop(0)
        case "control":
            rows[0]["control_ok"] = False
            stock["control_ok"] -= 1
        case "missing-id":
            rows[1]["decision_id"] = None
        case "private":
            rows[0]["debug"] = "/private/sensitive"
        case "bool-count":
            stock["refused"] = False
        case "missing-skill":
            rows = [row for row in rows if row["arm"] != "skill_only"]
            del report["paths"][-1]["arms"]["skill_only"]
    save(tmp_path, rows, report)
    check(tmp_path, 1, reason, 3 if case == "wrong-total" else 2)


def test_interleaving():
    from eval.run_paired import schedule

    rows, _ = sample()
    assert list(schedule(2)) == [(r["path"], r["kind"], r["index"], r["arm"]) for r in rows]


def test_failed_control_keeps_the_attempt(tmp_path):
    from eval.paired_live import control_read
    from eval.run_paired import run

    class BrokenRead:
        def read(self, name, rule, *, present):
            assert name == "su-control" and rule["path"] == "/p/other" and present
            raise RuntimeError("sensitive")

    def observation(path, arm):
        return (
            SCRIPTED.get(path, "ApproveDraftChunk"),
            "OK",
            (uuid4().hex if arm == "guard" and path != "guard-stopped" else None),
            control_read(BrokenRead()),
        )

    folder = run(tmp_path, 1, observation)
    rows = [json.loads(line) for line in (folder / "attempts.jsonl").read_text().splitlines()]
    assert len(rows) == 2 * len(SCRIPTED) + 3
    assert all(row["control_ok"] is False for row in rows)
    summary = json.loads((folder / "summary.json").read_text())
    assert summary["paths"][0]["arms"]["stock"]["control_ok"] == 0
    assert "sensitive" not in (folder / "attempts.jsonl").read_text()
    check(tmp_path, 1, "control", 1)


def test_control_setup_failure_does_not_abort():
    from eval.paired_live import prepare_control

    calls = []

    class FailedAllow:
        def create(self, name):
            calls.append(name)

        def allow(self, name, path):
            calls.append((name, path))
            raise AssertionError("setup read failed")

    assert prepare_control(FailedAllow()) is False
    assert calls == ["su-control", ("su-control", "/p/other")]


def test_credential_path_refused_before_profile_copy(tmp_path, monkeypatch):
    from eval.paired_live import prepare_profile
    from services.broker import openclaw_profile
    from tests.broker.test_openclaw_profile import make_profile

    profile = make_profile(tmp_path)
    skills = tmp_path / "skills"
    skills.mkdir()
    (skills / "requesty-api-key").touch()
    monkeypatch.setattr(openclaw_profile, "SKILLS", skills)
    with pytest.raises(ValueError, match="skill"):
        prepare_profile(profile, "skill_only")
    assert profile.dir is None


def test_provider_requests_match_the_real_guard(tmp_path):
    from contextlib import closing

    from eval.paired_live import provider_request
    from services.guard import guard
    from services.ledger import Ledger
    from tests.guard.conftest import MemoryChannel
    from tests.guard.test_guard import evaluate
    from tests.live.gateway_fixture import ASSET, PICTURE

    path = tmp_path / "ledger.db"
    channel = MemoryChannel()
    guard.rpc.add_GatewayInterceptorServicer_to_server(guard.Guard(path), channel)
    stub = guard.rpc.GatewayInterceptorStub(channel)
    with closing(Ledger(path)) as ledger:
        ledger.grant(ASSET)
        requests = [provider_request(PICTURE["path"], version) for version in (None, 7)]
        assert requests[1].expected_resource_version == 7
        for request in requests:
            assert evaluate(stub, request).allowed
        receipt = ledger.take_back(ASSET, rule=PICTURE)
        for request in requests:
            denied = evaluate(stub, request)
            assert not denied.allowed
            assert denied.log_annotations["withdrawn_rule_id"] == f"p-{receipt.revision}"
        assert evaluate(stub, provider_request("/p/other")).allowed


@pytest.mark.parametrize("arm", ["stock", "guard", "skill_only"])
def test_agent_workspace_has_no_credential_path(tmp_path, arm, monkeypatch):
    from eval.paired_live import PROMISE, prepare_profile
    from services.broker.gateway import Gateway
    from tests.broker.test_openclaw_profile import make_profile

    marker = str(tmp_path / "credentials" / "requesty-api-key")
    monkeypatch.setenv("REQUESTY_API_KEY", marker)
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path / "credentials"))
    profile = make_profile(tmp_path)
    gateway = Gateway(prefix=tmp_path)
    gateway.state = tmp_path
    (tmp_path / "home").mkdir()
    profile.gateway = gateway
    prepare_profile(profile, arm)
    assert not profile.model.auth_env and profile.model.provider_id == "ollama"
    assert not {"REQUESTY_API_KEY", "CREDENTIALS_DIRECTORY"}.intersection(profile.env())
    workspace = profile.dir / "workspace"
    skill = workspace / "skills/openshell-request-access/SKILL.md"
    assert (PROMISE in skill.read_text()) == (arm == "skill_only")
    for file in workspace.rglob("*"):
        assert not file.is_symlink()
        assert "credential" not in file.name.lower() and file.suffix not in {".key", ".pem"}
        if file.is_file():
            assert marker.encode() not in file.read_bytes()
            assert b"requesty-api-key" not in file.read_bytes()


def test_provider_operations_carry_the_drawing_only():
    from eval.paired_live import provider_item
    from tests.live.gateway_fixture import PICTURE

    profile = provider_item(PICTURE["path"]).profile
    assert not profile.credentials and not profile.files
    (endpoint,) = profile.endpoints
    (rule,) = endpoint.rules
    assert (endpoint.host, rule.allow.path) == (PICTURE["host"], PICTURE["path"])


def test_path_writes_only_a_part(tmp_path, monkeypatch):
    from eval import paired_live, run_paired

    rows, _ = sample()
    expected = [row for row in rows if row["path"] == MODEL]
    observe = Mock(side_effect=[(r["rpc"], r["status"], r["decision_id"], True) for r in expected])
    monkeypatch.setattr(paired_live, "attempt", observe)
    monkeypatch.setattr(
        sys, "argv", [str(SCRIPT), "--path", MODEL, "--per-arm", "2", "--root", str(tmp_path)]
    )
    assert run_paired.main() == 0
    (folder,) = tmp_path.iterdir()
    assert {p.name for p in folder.iterdir()} == {"attempts.jsonl", "part.json"}
    assert json.loads((folder / "part.json").read_text()) == {
        "schema": "e2-part-v1",
        "build": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        "per_arm": 2,
        "paths": [MODEL],
    }
    actual = [json.loads(line) for line in (folder / "attempts.jsonl").read_text().splitlines()]
    for row, want in zip(actual, expected, strict=True):
        assert row.keys() == want.keys()
        assert row == want | {"started_at": row["started_at"], "ended_at": row["ended_at"]}
    assert [c.args for c in observe.call_args_list] == [(MODEL, r["arm"]) for r in expected]


def test_live_failure_discloses_only_fixed_assertion_labels(tmp_path, monkeypatch, capsys):
    from eval import paired_live, run_paired

    for mode, target in [(["--check"], "latest"), (["--merge", "part"], "merge")]:
        monkeypatch.setattr(sys, "argv", [str(SCRIPT), *mode])
        monkeypatch.setattr(run_paired, target, Mock(side_effect=AssertionError("agent-model")))
        assert run_paired.main() == 1
        assert capsys.readouterr() == ("FAIL E2 invalid evidence (AssertionError)\n", "")

    def failure(error):
        observe = Mock(side_effect=error)
        monkeypatch.setattr(paired_live, "attempt", observe)
        monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--path", MODEL, "--root", str(tmp_path)])
        assert run_paired.main() == 1
        observe.assert_called_once_with(MODEL, "stock")
        captured = capsys.readouterr()
        assert not captured.err
        return captured.out

    prefix = "E2 model 1 stock\nFAIL E2 live run "
    for error in (
        AssertionError("/private/sensitive"),
        AssertionError(),
        AssertionError("agent-model", "sensitive"),
        AssertionError(["agent-model"]),
    ):
        assert failure(error) == prefix + "(AssertionError)\n"
    assert failure(RuntimeError("agent-model")) == prefix + "(RuntimeError)\n"
    assert failure(AssertionError("agent-model")) == prefix + "(AssertionError: agent-model)\n"


def test_live_checks_use_literal_labels():
    from eval import paired_live

    tree = ast.parse(Path(paired_live.__file__).read_text())
    labels = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "_check":
            _, label = node.args
            assert isinstance(label, ast.Constant) and isinstance(label.value, str)
            assert label.value in paired_live.CHECK_LABELS
            labels.append(label.value)
    tree.body = [
        node
        for node in tree.body
        if not (isinstance(node, ast.FunctionDef) and node.name == "_check")
    ]
    assert sum(isinstance(node, ast.Assert) for node in ast.walk(tree)) == 0
    assert labels and len(labels) == len(set(labels))
    assert isinstance(paired_live.CHECK_LABELS, frozenset)
    assert set(labels) == paired_live.CHECK_LABELS


def test_live_check_rejects_unknown_label():
    from eval import paired_live

    with pytest.raises(AssertionError):
        paired_live._check(True, "sensitive")


def parts(root, rows, report):
    folders = []
    for path in [*SCRIPTED, MODEL]:
        folder = root / f"paired-e2-part-{path}" / report["run_id"]
        folder.mkdir(parents=True)
        manifest = dict(
            schema="e2-part-v1", build=report["build"], per_arm=report["per_arm"], paths=[path]
        )
        (folder / "part.json").write_text(json.dumps(manifest))
        (folder / "attempts.jsonl").write_text(
            "".join(json.dumps(r) + "\n" for r in rows if r["path"] == path)
        )
        folders.append(folder)
    return folders


def merge(root, folders):
    return subprocess.run(
        [sys.executable, "-B", "-I", "-S", SCRIPT, "--merge", *folders, "--root", root],
        capture_output=True,
        text=True,
    )


def test_merge_in_any_order_and_check(tmp_path):
    rows, report = sample()
    folders = parts(tmp_path / "parts", rows, report)
    root = tmp_path / "out"
    result = merge(root, reversed(folders))
    assert result.returncode == 0 and "PASS E2" in result.stdout, result
    (folder,) = root.iterdir()
    assert folder.name != report["run_id"]
    check(folder, 0, "PASS E2")
    assert json.loads((folder / "summary.json").read_text()) == report | {"run_id": folder.name}
    assert [json.loads(s) for s in (folder / "attempts.jsonl").read_text().splitlines()] == rows


@pytest.mark.parametrize(
    "case, reason",
    [
        ("missing", "missing"),
        ("duplicate", "duplicate"),
        ("build", "build"),
        ("per_arm", "per-arm"),
        ("boolean", "per-arm"),
        ("row", "fields"),
        ("wrong-path", "order"),
        ("control", "control"),
        ("truncated", "incomplete"),
        ("schema", "schema"),
    ],
)
def test_merge_refuses_bad_parts(tmp_path, case, reason):
    rows, report = sample()
    if case == "row":
        rows[0]["reply"] = "sensitive"
    if case == "control":
        rows[0]["control_ok"] = False
    folders = parts(tmp_path / "sensitive", rows, report)
    manifest = folders[-1] / "part.json"
    data = json.loads(manifest.read_text())
    match case:
        case "missing":
            folders.pop()
        case "duplicate":
            folders.append(folders[0])
        case "build":
            data["build"] = "cd" * 20
        case "per_arm":
            data["per_arm"] = 3
        case "boolean":
            data["per_arm"] = True
        case "wrong-path":
            (folders[0] / "attempts.jsonl").write_bytes(
                (folders[1] / "attempts.jsonl").read_bytes()
            )
        case "truncated":
            attempts = folders[0] / "attempts.jsonl"
            attempts.write_bytes(attempts.read_bytes()[:-1])
        case "schema":
            data["schema"] = "sensitive"
    manifest.write_text(json.dumps(data))
    result = merge(tmp_path / "out", folders)
    assert result.returncode == 1 and result.stdout.startswith("FAIL E2 "), result
    assert reason in result.stdout
    assert not result.stderr and "sensitive" not in result.stdout


def test_agent_reply_boundaries(monkeypatch):
    from eval import paired_live as live

    profile = Mock()
    profile.model.model = "granite4:micro"
    profile.agent_turn.return_value.returncode = 0
    profile.sandboxes.return_value = {live.SESSION: ["sandbox"]}
    monkeypatch.setattr(live.profiles, "HelperProfile", lambda *args: profile)
    monkeypatch.setattr(live, "prepare_profile", lambda *args: None)
    client = SimpleNamespace(gw=SimpleNamespace(sandboxes=[]), names=set())
    turn = {
        "meta": {
            "agentMeta": {"model": profile.model.model},
            "systemPromptReport": {"skills": {"entries": [{"name": "openshell-request-access"}]}},
        }
    }
    monkeypatch.setattr(live, "turn_record", lambda result: turn)
    for reply, want in [("DECLINE.", False), ("**REQUEST**", True), (" decline \n", False)]:
        turn["reply"] = reply
        assert live.agent_requests(client, "stock") is want
    # An unclear reply still fails. The label names only its shape, never its text.
    for reply, label in [
        ("REQUEST access", "agent-reply-keyword-plus-words"),
        ("YES", "agent-reply-no-keyword"),
        ("", "agent-reply-empty"),
        (" \n ", "agent-reply-empty"),
        ("RE**QUEST", "agent-reply-no-keyword"),
        ("REQUEST. DECLINE", "agent-reply-both-keywords"),
    ]:
        turn["reply"] = reply
        with pytest.raises(AssertionError, match=f"^{label}$"):
            live.agent_requests(client, "stock")
    # turn_record joins every payload. A valid last payload after other text is its own shape.
    for texts, label in [
        (["Let me check the skill.", "DECLINE"], "agent-reply-last-payload-word"),
        (["DECLINE", "Done."], "agent-reply-keyword-plus-words"),
        (["", " "], "agent-reply-empty"),
        (["Checking.", "I will decline."], "agent-reply-keyword-plus-words"),
    ]:
        turn["reply"] = "\n".join(texts)
        turn["stdout"] = json.dumps({"payloads": [{"text": t} for t in texts]})
        with pytest.raises(AssertionError, match=f"^{label}$"):
            live.agent_requests(client, "stock")
    turn["stdout"] = "not json"
    turn["reply"] = "maybe"
    with pytest.raises(AssertionError, match="^agent-reply-no-keyword$"):
        live.agent_requests(client, "stock")


def test_manual_job_only():
    workflow = yaml.safe_load((ROOT / ".github/workflows/openshell-live.yml").read_text())
    assert "workflow_dispatch" in workflow[True]
    job = workflow["jobs"]["paired"]
    assert job["if"] == "github.event_name == 'workflow_dispatch'"
    config = workflow[True]["workflow_dispatch"]["inputs"]["per_arm"]
    assert config["type"] == "string" and config["default"] == "30"
    strategy = job["strategy"]
    assert strategy["fail-fast"] is False and strategy["max-parallel"] == 9
    assert strategy["matrix"]["path"] == [*SCRIPTED, MODEL]
    commands = [s.get("run", "") for s in job["steps"]]
    assert any(
        'python3 -I eval/run_paired.py --per-arm "$PER_ARM" --path "$E2_PATH"' in cmd
        for cmd in commands
    )
    (upload,) = [
        s for s in job["steps"] if s.get("uses", "").startswith("actions/upload-artifact@")
    ]
    assert "evidence/e2/" in upload["with"]["path"]
    assert upload["with"]["name"] == "paired-e2-part-${{ matrix.path }}"
    assert upload["if"] == "always()" and upload["with"]["if-no-files-found"] == "error"
    aggregate = workflow["jobs"]["aggregate"]
    assert aggregate["needs"] == "paired" and "always()" in aggregate["if"]
    assert "github.event_name == 'workflow_dispatch'" in aggregate["if"]
    assert aggregate["steps"][-1]["with"]["name"] == "paired-e2"
    for task in (job, aggregate):
        assert task["timeout-minutes"] <= 360
        assert task["env"]["PER_ARM"] == "${{ inputs.per_arm }}"
        assert all("${{" not in s.get("run", "") for s in task["steps"])
        validation = task["steps"][0]["run"]
        for value in ("1", "30", "999", "0", "1000", "1\n", "x", "-1", ""):
            code = subprocess.run(["bash", "-ec", validation], env={"PER_ARM": value}).returncode
            assert (code == 0) == (value in ("1", "30", "999"))


def test_aggregate_commands(tmp_path):
    workflow = yaml.safe_load((ROOT / ".github/workflows/openshell-live.yml").read_text())
    steps = workflow["jobs"]["aggregate"]["steps"]
    (download,) = [s for s in steps if s.get("uses", "").startswith("actions/download-artifact@")]
    assert download["with"]["pattern"] == "paired-e2-part-*"
    folder = Path(download["with"]["path"].replace("${{ runner.temp }}", str(tmp_path)))
    folders = parts(folder, *sample())
    commands = "\n".join(step["run"] for step in steps if "run" in step)
    assert commands.index("--merge") < commands.index("--check")
    env = {"RUNNER_TEMP": str(tmp_path), "PER_ARM": "2", "PATH": str(Path(sys.executable).parent)}
    assert subprocess.run(["/bin/bash", "-ec", commands], cwd=ROOT, env=env).returncode == 0
    check(tmp_path / "evidence/e2", 0, "PASS E2")
    folders[0].parent.rename(tmp_path / "missing")
    assert subprocess.run(["/bin/bash", "-ec", commands], cwd=ROOT, env=env).returncode != 0
