"""Exercise the public API in memory, with the core scene's fake origin."""

import json
import secrets
import shutil
import subprocess
import sys
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime
from io import BytesIO
from threading import Event
from urllib.error import HTTPError
from urllib.parse import urlsplit

import pytest

import verify_evidence as base
from eval import run_core_scene as scene
from services.api.app import ApiApp
from services.api.session import Sessions
from services.evidence.run_folder import write_run
from services.ledger import Ledger
from services.renderer_py.render import approved_recipe, render
from services.workshop.config import Config
from services.workshop.service import Workshops
from tests.api.test_app import ORIGIN
from tests.eval.test_run_core_scene import ASSET, BOX, HOST, SHA, Product
from tests.workshop.doubles import RecordingEnvironment
from tests.workshop.test_service import HELPERS, PLAIN

SCRIPT = base.ROOT / "eval/run_takeback.py"


def stamp():
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%S.%fZ")


def visit(root, number, fault=""):
    from eval import run_takeback as runner

    root.mkdir(exist_ok=True)
    work = root / stamp()
    work.mkdir()
    product = Product(work, scene.drawing())
    plain = {name: render(approved_recipe(name)) for name in PLAIN}
    env = RecordingEnvironment(HELPERS, product.png, plain, [])
    broken = fault in ("rebuild", "pending", "unverified")
    if broken or fault == "incomplete":
        env.status = "incomplete"
    if fault in ("superseded", "early-stop"):
        env.status = "superseded"
    config = Config(work / "origin", HOST, work / "rooms", approval_timeout=5)
    hold = Event()
    downloading = number == 1 and fault != "missed"
    if not downloading:
        hold.set()
    reads = [{}, {}]
    secrets_seen = []
    done = False
    creations = []
    open_seen = Event()
    delayed = []

    def make(job, decide):
        def approve(draft):
            return decide(replace(draft, host=HOST, binary=scene.WORKER))

        answer = RecordingEnvironment.make_card(env, job, approve)
        assert hold.wait(8)
        return answer

    def withdraw(asset, origin, helpers, on_event):
        hold.set()
        events = [
            dict(event="takeback.committed", bindings={helpers[0]: BOX}),
            dict(event="policy.loaded", helper=helpers[0], version=77),
            dict(
                event="download.cut" if downloading else "download.none_open",
                helper=helpers[0],
                evidence=product.cut,
            ),
        ]
        now = datetime.now(UTC).isoformat()
        if fault == "early-stop":
            # The broker can find no remaining rules before pushing any policy.
            events = [events[0], dict(event="takeback.superseded")]
        if fault == "closed":
            product.cut["before"] = product.cut["before"] | {"completed": 1}
        env.events = [row | dict(time=now) for row in events]
        result = RecordingEnvironment.take_back(env, asset, origin, helpers, on_event)
        folder = env.path.parent / "takeback"
        folder.mkdir()
        (folder / "events.jsonl").write_text("".join(json.dumps(r) + "\n" for r in result.events))
        if fault in ("rebuild", "pending"):
            with closing(Ledger(env.path)) as ledger:
                result_version = original(ledger)[0].version
                if fault == "rebuild":
                    ledger.mark_failed(result_version)
                failed.add(result_version)
        return result

    def transport(request, timeout):
        nonlocal done
        url = urlsplit(request.full_url)
        route = url.path.split("/")[-1]
        body = request.data or b""
        if route == "workshops":
            creations.append((work / "attempt.json").exists())
            if fault == "closing" and len(creations) == 1:
                raise HTTPError(request.full_url, 503, BOX, {}, BytesIO())
        if route == "picture" and fault == "killed":
            raise KeyboardInterrupt
        if fault == "timeout" and route == "takeback":
            raise TimeoutError(BOX)
        if route == "takeback":
            assert timeout == 480
            if fault == "race":
                hold.set()
                service.wait_for_jobs(env.wid, 5)
        elif open_seen.is_set() and not done:
            delayed.append(route)
        auth = request.get_header("Authorization")
        if auth:
            secrets_seen.append(auth.split()[1])
        fields = dict(
            REQUEST_METHOD=request.get_method(),
            PATH_INFO=url.path,
            QUERY_STRING=url.query,
            CONTENT_LENGTH=str(len(body)),
            CONTENT_TYPE=request.get_header("Content-type"),
            HTTP_AUTHORIZATION=auth,
            **{"wsgi.input": BytesIO(body)},
        )
        codes = []
        raw = b"".join(app(fields, lambda status, _: codes.append(int(status.split()[0]))))
        if route == "picture":
            secrets_seen.append(json.loads(raw)["asset_id"])
            statuses = {"credit": [503, 402], "fallback": [402, 200], "busy": [402, 503]}
            tries = [{"status": status} for status in statuses.get(fault, [200])]
            (env.path.parent / "model-requests.jsonl").write_text(
                json.dumps(dict(tries=tries)) + "\n"
            )
        if route == "takeback":
            done = True
            if fault == "slow":
                raise HTTPError(request.full_url, 503, BOX, {}, BytesIO())
        if done and route == "events" and fault == "lost":
            raw = raw.replace(b"card.released", b"card.failed")
        if done and route == "receipt" and fault == "extra":
            raw = json.dumps(json.loads(raw) | {"debug": "internal-box"}).encode()
        if "/cards/" in url.path:
            assert request.get_method() == "GET"
            reads[done][route] = raw if codes[0] == 200 else None
        if codes[0] >= 400:
            raise HTTPError(request.full_url, codes[0], BOX, {}, BytesIO(raw))
        return BytesIO(raw)

    env.make_card = make
    env.take_back = withdraw
    if fault in ("rebuild", "pending"):
        failed = set()
        original = Ledger.pending

        def pending(ledger):
            jobs = original(ledger)
            return [job for job in jobs if job.version not in failed]

    with closing(Workshops(config, env.factory)) as service, pytest.MonkeyPatch.context() as patch:
        if fault in ("rebuild", "pending"):
            patch.setattr(Ledger, "pending", pending)
        if fault == "unverified":
            from services.workshop.environment import read_rebuilds

            def rebuild(asset, revision):
                RecordingEnvironment.rebuild(env, asset, revision)
                with closing(Ledger(env.path)) as ledger:
                    ledger.db.execute(
                        "UPDATE versions SET release_protocol=NULL "
                        "WHERE id=(SELECT MAX(id) FROM versions)"
                    )
                    ledger.db.commit()
                    return read_rebuilds(ledger, asset, revision, {})

            patch.setattr(env, "rebuild", rebuild)
        app = ApiApp(service, Sessions(secrets.token_bytes(32)), ORIGIN)
        patch.setenv("SAY_UNCHEESE_EVIDENCE_ROOT", str(config.evidence_root))
        patch.setattr(
            scene, "installed_release", lambda: SHA if not done or fault != "build" else "b" * 40
        )
        patch.setattr(scene, "services_active", lambda: fault != "down" or not hasattr(env, "wid"))
        patch.setattr(scene._OPENER, "open", transport)

        def counters(_):
            if downloading and len(env.decisions) == 3:
                open_seen.set()
                return product.admin(ASSET)
            return {"helpers": {}}

        admin = type("Admin", (), {"counters": staticmethod(counters), "token": BOX})()
        picture = scene.cp.Asset(
            HOST, ASSET, product.job.asset_sha256, len(product.png), admin, "/p/"
        )
        patch.setattr(
            scene, "assets", lambda _: (picture, replace(picture, asset_id="other-asset"))
        )
        if fault == "closing":
            patch.setattr(runner.time, "sleep", lambda _: None)
        try:
            if fault == "killed":
                with pytest.raises(KeyboardInterrupt):
                    runner.run(work, work.name, number)
                return None, work
            code = runner.run(work, work.name, number)
            if fault == "closing":
                assert creations == [False, False]
        finally:
            hold.set()
        folder = work / "public" / work.name
        saved = {p.name: p.read_bytes() for p in folder.iterdir()}
        assert runner.run(work, work.name, number) != 0
        assert saved == {p.name: p.read_bytes() for p in folder.iterdir()}
        for value in [*secrets_seen, BOX, "internal-box", str(work), getattr(env, "wid", ASSET)]:
            assert value.encode() not in b"".join(saved.values())
        if not fault:
            assert code == 0, saved["attempts.jsonl"]
            assert base.verify_folder(folder, SHA) is None
            receipt = base.loads(saved["receipt.json"])
            assert reads[1].keys() == {r["card"] for r in receipt["cards"]}
            assert not delayed
            assert len(reads[0]) == 8
            assert list(reads[0].values()).count(None) == receipt["N"]
            assert set(plain.values()) <= set(reads[0].values())
            assert (
                sum(v in plain.values() and reads[1][k] == v for k, v in reads[0].items())
                == receipt["U"]
                == 2
            )
            assert list(reads[1].values()).count(None) == receipt["N"]
    return code, folder


def check(path):
    return subprocess.run(
        [sys.executable, "-I", "-S", "-B", str(SCRIPT), "--check", str(path)],
        capture_output=True,
        text=True,
        cwd=path.parent,
    )


@pytest.fixture(scope="module")
def batch(tmp_path_factory):
    root = tmp_path_factory.mktemp("visits")
    out = root / "evidence"
    out.mkdir()
    for number in range(1, 4):
        _, folder = visit(root, number)
        shutil.copytree(folder, out / folder.name)
    return out


def test_counts(batch):
    result = check(batch)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == dict(
        attempts=3, passed=3, uncounted=0, stopped=None, N=16, K=16, F=0, U=6, D=0, S=2, build=SHA
    )


def test_empty(tmp_path):
    assert check(tmp_path).returncode == 1


@pytest.mark.parametrize(
    "fault,reason",
    [
        ("missed", "case-not-reached"),
        ("timeout", "timeout"),
        ("credit", "model-credit"),
        ("build", "release-changed"),
        ("down", "service-down"),
        ("closed", "case-not-reached"),
    ],
)
def test_failed_attempt(tmp_path, fault, reason):
    code, folder = visit(tmp_path, 1, fault)
    row = base.loads((folder / "attempts.jsonl").read_bytes())
    assert row["number"] == 1 and row["case"] == "downloading"
    assert row["outcome"] == ("timeout" if fault == "timeout" else "fail")
    assert row["reason"] == reason
    assert code == (1 if fault in ("missed", "timeout", "closed") else 2)
    totals = json.loads(check(folder.parent).stdout)
    assert (totals["attempts"], totals["passed"]) == (1, 0)

    if fault in ("build", "closed"):
        assert totals["uncounted"] == 0 and totals["N"] == 6
        assert totals["stopped"] == (reason if code == 2 else None)
        return
    assert totals["uncounted"] == 1
    assert totals["stopped"] == (reason if code == 2 else None)
    assert all(totals[k] is None for k in "NKFUDS")


@pytest.mark.parametrize("fault", ["rebuild", "pending", "unverified", "superseded", "incomplete"])
def test_failed_rebuild_counts(tmp_path, fault):
    code, folder = visit(tmp_path, 1, fault)
    row = base.loads((folder / "attempts.jsonl").read_bytes())
    assert code == 1 and row["outcome"] == "fail" and row["reason"] == "not-complete"
    assert base.verify_folder(folder, SHA) is None
    receipt = base.loads((folder / "receipt.json").read_bytes())
    failures = int(fault not in ("incomplete", "superseded"))
    if failures:
        assert receipt["F" if fault == "rebuild" else fault] == 1
    assert json.loads(check(folder.parent).stdout) == dict(
        attempts=1,
        passed=0,
        uncounted=0,
        stopped=None,
        build=SHA,
        N=6,
        K=6 - failures,
        F=failures,
        U=2,
        D=0,
        S=0,
    )


def test_superseded_before_policy_push(tmp_path):
    code, folder = visit(tmp_path, 1, "early-stop")
    assert code == 1
    assert base.loads((folder / "attempts.jsonl").read_bytes())["reason"] == "not-complete"
    assert base.verify_folder(folder, SHA) == "missing"
    totals = json.loads(check(folder.parent).stdout)
    assert totals["N"] == 6 and totals["passed"] == totals["uncounted"] == 0


def test_ready_after_failure(tmp_path):
    code, folder = visit(tmp_path, 3, "incomplete")
    assert code == 1
    assert base.loads((folder / "receipt.json").read_bytes())["state"] == "ready"


@pytest.mark.parametrize("fault", ["fallback", "busy"])
def test_credit_fallback(tmp_path, fault):
    code, folder = visit(tmp_path, 1, fault)
    assert code == 0 and check(folder.parent).returncode == 0


@pytest.mark.parametrize(
    "fault",
    [
        "gap",
        "order",
        "build",
        "verifier",
        "count",
        "verdict",
        "late",
        "case",
        "summary",
        "bytes",
        "missing",
        "release",
        "finished",
        "disguised",
        "unavailable",
        "snapshot",
        "poll-release",
        "poll-finish",
    ],
)
def test_refuse(batch, tmp_path, fault):
    from eval import run_takeback as runner

    out = tmp_path / "runs"
    out.mkdir()
    for i, folder in enumerate(sorted(batch.iterdir()), 1):
        if fault == "gap" and i == 2:
            continue
        run, records, data = base.read_folder(folder)
        receipt = base.loads(data["receipt.json"])
        attempt = base.loads(data["attempts.jsonl"])
        controls = base.loads(data["controls.json"])
        (proof,) = [r for r in records if r["event"] == "observation"]
        if i == 2:
            if fault == "order":
                attempt.update(case="all-made", scenario="takeback-all-made")
                run["scenario"] = attempt["scenario"]
            if fault == "build":
                run["build"] = attempt["build"] = "b" * 40
            if fault == "verifier":
                controls[0]["passed"] = False
            if fault == "count":
                receipt["K"] -= 1
            if fault == "verdict":
                (item,) = [c for c in receipt["cards"] if c["card"] == "c7"]
                assert item["state"] == "unchanged"
                item["state"] = "changed"
            if fault == "late":
                records.append(
                    dict(
                        layer="ledger",
                        source="ledger.db:events:999",
                        event="send",
                        revision=2,
                        version=receipt["rows"][0]["old_version_id"],
                        time_ms=None,
                    )
                )
            if fault == "bytes":
                proof["after"][next(iter(proof["before"]))] = "e" * 64
            if fault == "missing":
                proof["after"].popitem()
            if fault == "release":
                proof["released"] = []
            if fault == "snapshot":
                next(r for r in records if r.get("picture"))["snapshot"] = "bad"
            if fault == "unavailable":
                proof["before"].pop(
                    next(k for k in proof["pictures"] if k not in proof["released"]), None
                )
            if fault == "disguised":
                run["complete"] = False
        if i == 1 and fault == "case":
            proof["download"]["completed"] = 1
        if (i == 2 and fault == "poll-release") or (i == 3 and fault == "poll-finish"):
            proof["cursor"] = proof["replay"][0][0] - 1
        if i == 3 and fault == "finished":
            proof["finished"].pop()
        write_run(
            out / folder.name,
            records=records,
            receipt=receipt,
            controls=controls,
            attempts=[attempt],
            **{
                k: run[k]
                for k in ("build", "scenario", "started_at", "finished_at", "complete", "inputs")
            },
        )
    if fault == "summary":
        assert runner.report(out, summary=True) == 0
        assert check(out).returncode == 0
        path = out / "summary.json"
        path.write_text(json.dumps(base.loads(path.read_bytes()) | {"passed": 0}))
    assert check(out).returncode == 1


def test_release_after_poll(tmp_path):
    code, folder = visit(tmp_path, 1, "race")
    assert code == 0
    _, records, _ = base.read_folder(folder)
    proof = next(r for r in records if r["event"] == "observation")
    (card,) = proof["released"]
    assert proof["missing_before"] == [card] and proof["before"][card] is None
    assert len(proof["finished"]) == 6
    assert proof["after"][card] == next(
        r["digest"] for r in records if r["event"] == "queue" and f"c{r['version']}" == card
    )
    result = json.loads(check(folder.parent).stdout)
    assert result["S"] == 1 and result["N"] == 5


def test_bad_digest_before_publish(tmp_path, monkeypatch):
    from eval import run_takeback as runner

    original = runner.ledger_evidence

    def corrupt(*args):
        rows = original(*args)
        next(r for r in rows if r.get("picture"))["digest"] = "A" * 64
        return rows

    monkeypatch.setattr(runner, "ledger_evidence", corrupt)
    code, folder = visit(tmp_path, 1, "digest")
    assert code == 1 and list(folder.iterdir()) == [folder / "attempts.jsonl"]


def test_limits():
    from eval import run_takeback as runner

    assert (runner.APPROVAL, scene.TAKEBACK_SECONDS, runner.RECEIPT) == (600, 480, 120)


@pytest.mark.parametrize("fault", ["slow", "extra"])
def test_receipt_after_takeback(tmp_path, fault):
    code, folder = visit(tmp_path, 1, fault)
    assert code == 0 and check(folder.parent).returncode == 0


def test_lost_release(tmp_path):
    code, folder = visit(tmp_path, 2, "lost")
    assert code == 1
    assert base.loads((folder / "attempts.jsonl").read_bytes())["reason"] == "case-not-reached"


def test_closing_workshop(tmp_path):
    code, folder = visit(tmp_path, 1, "closing")
    assert code == 0 and check(folder.parent).returncode == 0


def test_creation_deadline(tmp_path, monkeypatch, capsys):
    from eval import run_takeback as runner

    tries = []
    monkeypatch.setattr(scene, "installed_release", lambda: SHA)
    monkeypatch.setattr(scene, "services_active", lambda: True)
    monkeypatch.setattr(scene, "assets", lambda _: (type("Asset", (), {"host": HOST}), None))

    def closing_room(host):
        tries.append(host)
        raise HTTPError(host, 503, BOX, {}, BytesIO())

    def sleep(seconds):
        assert seconds > 0
        raise TimeoutError

    monkeypatch.setattr(scene, "Visitor", closing_room)
    monkeypatch.setattr(runner.time, "sleep", sleep)
    assert runner.run(tmp_path, stamp(), 1) != 0
    assert tries == [HOST]
    assert not (tmp_path / "attempt.json").exists()
    assert not list(tmp_path.glob("public/*"))
    assert "10 minutes" in capsys.readouterr().err


def test_recover_interrupted(tmp_path):
    _, work = visit(tmp_path, 1, "killed")
    assert (work / "attempt.json").is_file()
    cmd = [sys.executable, "-I", "-B", str(SCRIPT), "recover", str(work), work.name, "1"]
    assert subprocess.run(cmd, capture_output=True).returncode == 0
    folder = work / "public" / work.name
    row = base.loads((folder / "attempts.jsonl").read_bytes())
    assert row == base.loads((work / "attempt.json").read_bytes()) | dict(
        outcome="fail", reason="interrupted"
    )
    assert json.loads(check(folder.parent).stdout)["uncounted"] == 1
    assert subprocess.run(cmd, capture_output=True).returncode != 0


def test_idle_wait(monkeypatch):
    from eval import run_takeback as runner

    states = [1, 1, 0]

    def status(url, timeout):
        assert url == "https://api.example.test/status.json"
        return BytesIO(json.dumps(dict(workshops_open=states.pop(0))).encode())

    monkeypatch.setattr(scene._OPENER, "open", status)
    monkeypatch.setattr(runner.time, "sleep", lambda _: None)
    monkeypatch.setattr(scene, "installed_release", lambda: SHA)
    monkeypatch.setattr(scene, "services_active", lambda: True)
    monkeypatch.setenv("SAY_UNCHEESE_PICTURE_HOST", HOST)
    monkeypatch.setenv("SAY_UNCHEESE_MODEL_ROUTE", "requesty")
    runner.wait_idle()
    assert not states


@pytest.mark.parametrize(
    "value, accepted",
    [*((str(n), True) for n in range(31)), *((v, False) for v in ("31", "07", "", "1 2"))],
)
def test_the_vm_accepts_every_saved_attempt_number_of_the_plan(value, accepted):
    # The VM saves the last attempt number after each visit. Thirty visits need 0 to 30.
    text = (base.ROOT / "deploy/run_takeback.sh").read_text()
    (line,) = [row for row in text.splitlines() if row.startswith("[[ $previous =~ ")]
    check = subprocess.run(
        ["bash", "-c", 'previous="$1"; ' + line.replace(" || exit 4", ""), "check", value],
        capture_output=True,
        timeout=5,
    )
    assert (check.returncode == 0) is accepted


@pytest.mark.parametrize(
    "fault",
    [
        "resume",
        "copy",
        "credit",
        "masked",
        "stale",
        "busy",
        "gap",
        "empty",
        "killed",
        "drop",
        "limit",
    ],
)
def test_wrapper(tmp_path, fault):
    """Run both sides of the shell wrapper with local stand-ins for IAP and systemd."""
    import os

    paths = [
        "deploy/run_takeback.sh",
        "deploy/systemd/say-uncheese-worker.service",
        "eval/PREREG.md",
        "eval/PREREG.sha256",
        "eval/takeback_cases.json",
        "eval/run_takeback.py",
        "verify_evidence.py",
        "services/evidence/run_folder.py",
        "services/evidence/receipts.py",
    ]
    for name in paths:
        target = tmp_path / name
        target.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(base.ROOT / name, target)
    git = tmp_path / "git"
    git.write_text("""#!/usr/bin/env bash
case "$1" in
 status) exit 0 ;;
 rev-parse) printf '%040d\\n' 0 ;;
 ls-files) printf 'eval/PREREG.md\\0' ;;
 *) exit 31 ;;
esac
""")
    git.chmod(0o700)
    gcloud = tmp_path / "gcloud"
    gcloud.write_text(r"""#!/usr/bin/env bash
set -eu
[[ $* == *--tunnel-through-iap* ]] || exit 77
if [[ $2 == scp ]]; then
  echo copy >> calls
  [[ $fault != copy || -e retry ]] || exit 42
  stage=${@: -2:1}
  cp -R "$PWD/${stage##*/}" "${@: -1}"
elif [[ $* == *flock* ]]; then
  command=${!#}
  read -r stage stamp expected number <<<"${command##*-- }"
  # Pass the shell program through a fresh bash, like the remote login.
  stage=$PWD/${stage##*/}
  export scratch=$PWD SUDO_USER=caller
  cat > remote
  sed -e "s|/opt/say-uncheese/app|$PWD|g" \
      -e "s|/var/lib/say-uncheese-takeback|$PWD/state|g" \
      -e 's/fingerprint remote/cd "$scratch\/app" \&\& fingerprint remote/g' remote > job
  bash -s -- "$stage" "$stamp" "$expected" "$number" <<BODY
$(cat stubs)
$(cat job)
BODY
fi
""")
    gcloud.chmod(0o700)
    (tmp_path / "stubs").write_text(r"""
readlink() { pwd -P; }
systemctl() {
  case "$1" in
    show) echo 42 ;;
    is-active) return 0 ;;
    list-units) return 0 ;;
    *) exit 71 ;;
  esac
}
sudo() {
  [[ $1 == -u ]] || exit 72
  shift 2
  case "$1" in
    mktemp) mktemp -d "$scratch/work.XXXXXX" ;;
    rm) return 0 ;;
    *) "$@" ;;
  esac
}
systemd-run() {
  [[ $* == *--property=User=uncheese-gw* && $* != *requesty-api-key* ]] || exit 73
  if [[ $* == *wait_idle* ]]; then
    echo idle >> calls
    [[ $fault != busy ]]
    return
  fi
  while [[ $1 != -- ]]; do shift; done
  shift
  if [[ $5 == recover ]]; then
    python3 -B -m eval.run_takeback recover "$6" "$7" "$8"
    return
  fi
  [[ $4 == eval.run_takeback && $5 == run && -f $6/background ]] || exit 74
  if [[ $fault == limit && ! -e retry ]]; then return 3; fi
  echo "run $8" >> calls
  mkdir -p "$6/public"
  if [[ $fault != killed ]]; then mkdir "$6/public/$7"; fi
  python3 -I -B - "$6/public/$7/attempts.jsonl" "$7" "$8" "$fault" <<'VISIT'
import json,sys
from pathlib import Path
from datetime import datetime,timezone
path,stamp,num,fault=sys.argv[1:]
case=json.load(open('eval/takeback_cases.json'))[int(num)-1]
row=dict(number=int(num),run_id=stamp,case=case,build="0"*40,scenario="takeback-"+case,
         started_at=datetime.now(timezone.utc).isoformat(),outcome="fail",
         reason="model-credit" if fault in ("credit","masked") else "case-not-reached")
marker = Path(path).parents[2] / "attempt.json"
marker.write_text(json.dumps({k:v for k,v in row.items() if k not in ("outcome","reason")}))
if fault != "killed":
    with open(path,"x") as f: print(json.dumps(row),file=f)
VISIT
  if [[ $fault == drop ]]; then exit 255; fi
  if [[ $fault == killed ]]; then return 137; fi
  if [[ $fault == credit ]]; then return 2; fi
  return 1
}
""")
    (tmp_path / "RELEASE").write_text("0" * 40)
    # The remote release has just the single file listed by the fake git.
    app = tmp_path / "app"
    (app / "eval").mkdir(parents=True)
    shutil.copyfile(tmp_path / "RELEASE", app / "RELEASE")
    shutil.copyfile(base.ROOT / "eval/PREREG.md", app / "eval/PREREG.md")
    if fault == "stale":
        (app / "eval/PREREG.md").write_text("other release")
    (tmp_path / "calls").touch()

    def launch(*args):
        return subprocess.run(
            ["bash", "deploy/run_takeback.sh", "fixture", *map(str, args)],
            cwd=tmp_path,
            env=dict(os.environ, PATH=str(tmp_path) + os.pathsep + os.environ["PATH"], fault=fault),
            capture_output=True,
            text=True,
            timeout=15,
        )

    first = launch(
        2 if fault == "gap" else 1,
        1 if fault in ("resume", "empty", "killed", "drop", "limit") else 3,
    )
    calls = tmp_path / "calls"
    root = tmp_path / "evidence/takeback"
    if fault == "limit":
        assert first.returncode != 0 and not list(root.iterdir())
        (tmp_path / "retry").touch()
        assert launch(1, 1).returncode == 0
    elif fault in ("empty", "drop", "killed", "copy"):
        if fault == "empty":
            assert first.returncode == 0
            root.rename(tmp_path / "other-checkout")
        else:
            assert first.returncode != 0
        again = launch(1, 1)
        assert again.returncode != 0 and "recover" in again.stderr
        (tmp_path / "retry").touch()
        recovered = launch("recover")
        assert recovered.returncode == 0, recovered.stderr
        assert calls.read_text().splitlines().count("run 1") == 1
        assert check(root).returncode == 0
        (log,) = root.glob("*/attempts.jsonl")
        expected = "interrupted" if fault == "killed" else "case-not-reached"
        assert base.loads(log.read_bytes())["reason"] == expected
        (last,) = (tmp_path / "state").glob("*/last")
        assert last.read_text().strip() == "1"
        assert last.parent.name == (tmp_path / "eval/PREREG.sha256").read_text().split()[0]
    elif fault == "resume":
        assert first.returncode == 0, first.stderr
        again = launch(1, 3)
        assert again.returncode == 0, again.stderr
        assert calls.read_text().splitlines() == [
            s for n in (1, 2, 3) for s in ("idle", f"run {n}", "copy")
        ]
        assert check(tmp_path / "evidence/takeback").returncode == 0
    else:
        assert first.returncode != 0
        if fault in ("credit", "masked"):
            assert launch(1, 3).returncode != 0
            assert calls.read_text().splitlines() == ["idle", "run 1", "copy"]
        elif fault == "busy":
            assert calls.read_text().splitlines() == ["idle", "copy"]
        else:
            assert "run" not in calls.read_text()
