"""Exercise the recorder with a phone receipt fixture and fake device commands."""

import hashlib
import json
import subprocess
import sys
from contextlib import closing
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import check_device_run as checker  # noqa: E402
import record_device_run  # noqa: E402

from services.ledger import Ledger  # noqa: E402
from tests.ledger.helpers import A, B, draw, ready, verify_draw  # noqa: E402

FIXTURE = ROOT / "ios/SayUncheeseTests/Fixtures/receipt-done.json"


@pytest.fixture
def visit():
    receipt = json.loads(FIXTURE.read_bytes())
    stamp = datetime.now(timezone(timedelta(hours=-5)))
    return receipt | {"workshop_id": "workshop-example", "ran_at": stamp.isoformat()}


def record(tmp_path, visit, runner, platform="ios", device="test-id", *, events=None):
    path = tmp_path / "visit.json"
    path.write_text(json.dumps(visit, indent=2) + "\n")
    args = [
        "--platform",
        platform,
        "--device",
        device,
        "--receipt",
        str(path),
        "--distribution",
        "test channel",
        "--out",
        str(tmp_path / "device" / f"{platform}.json"),
    ]
    if events is not None:
        args.extend(["--events", str(events)])
    return record_device_run.main(args, runner=runner)


def ios_runner(reality="physical", missing=None):
    hardware = {"marketingName": "iPhone 17 Pro", "reality": reality}
    properties = {"osVersionNumber": "26.2"}
    app = {"bundleIdentifier": "app.sayuncheese.ios", "version": "1.3", "bundleVersion": "42"}
    for fields in (hardware, properties, app):
        fields.pop(missing, None)

    def run(command):
        assert command[:4] == ["xcrun", "devicectl", "device", "info"]
        assert command[5:7] == ["--device", "test-id"]
        assert command[-2] == "--json-output"
        if command[4] == "details":
            assert command[7:-2] == []
            result = {"hardwareProperties": hardware, "deviceProperties": properties}
        else:
            assert command[4] == "apps" and command[7:-2] == ["--include-all-apps"]
            result = {"apps": [{"bundleIdentifier": "other.app", "version": "9"}, app]}
        Path(command[-1]).write_text(json.dumps({"result": result}))
        return ""

    return run


def android_runner(serial, qemu, hardware="tokay", boot_qemu=""):
    def run(command):
        assert command[:4] == ["adb", "-s", serial, "shell"]
        return {
            "getprop ro.product.model": "Pixel 9\r\n",
            "getprop ro.build.version.release": "16\n",
            "getprop ro.kernel.qemu": qemu + "\n",
            "getprop ro.boot.qemu": boot_qemu + "\n",
            "getprop ro.hardware": hardware + "\n",
            "dumpsys package app.sayuncheese.android": (
                "    versionCode=73 minSdk=26 targetSdk=36\n    versionName=2.1.0\n"
            ),
        }[" ".join(command[4:])]

    return run


def test_ios_record(tmp_path, visit):
    assert record(tmp_path, visit, ios_runner()) == 0
    result = json.loads((tmp_path / "device/ios.json").read_bytes())
    assert checker.problems(result) == []
    assert result["device"] == "iPhone 17 Pro" and result["os"] == "iOS 26.2"
    assert result["version"] == "1.3" and result["build"] == "42"
    assert result["physical"] is True
    assert result["distribution"] == "test channel"
    assert result["workshop_id"] == visit["workshop_id"]
    stamp = datetime.fromisoformat(visit["ran_at"]).astimezone(UTC)
    assert result["ran_at"] == stamp.strftime("%Y-%m-%dT%H:%M:%SZ")
    counts = {key: visit[key] for key in checker.COUNTS}
    assert result["receipt"] == counts | {"status": visit["takeback"]}
    source = tmp_path / "visit.json"
    assert source.name in result["source"] and str(tmp_path) not in result["source"]
    assert hashlib.sha256(source.read_bytes()).hexdigest() in result["source"]


@pytest.mark.parametrize(
    "serial,qemu,hardware,boot_qemu,physical",
    [
        ("phone", "0", "tokay", "", True),
        # Read from a Pixel 10 over adb on 2026-12-23: ro.kernel.qemu and ro.boot.qemu
        # empty, ro.hardware frankel.
        ("phone-serial", "", "frankel", "", True),
        ("virtual", "1", "tokay", "", False),
        ("emulator-5554", "", "ranchu", "", False),
        ("localhost:5555", "", "ranchu", "", False),
        ("localhost:6520", "", "cutf_cvm", "", False),
        ("virtual", "", "tokay", "1", False),
    ],
)
def test_android_record(tmp_path, visit, serial, qemu, hardware, boot_qemu, physical):
    out = tmp_path / "device/android.json"
    out.parent.mkdir()
    out.write_text("previous")
    previous = tmp_path / "previous"
    previous.hardlink_to(out)
    runner = android_runner(serial, qemu, hardware, boot_qemu)
    assert record(tmp_path, visit, runner, "android", serial) == 0
    assert previous.read_text() == "previous"
    result = json.loads(out.read_bytes())
    assert checker.problems(result) == []
    assert result["device"] == "Pixel 9" and result["os"] == "Android 16"
    assert result["physical"] is physical
    assert result["version"] == "2.1.0" and result["build"] == "73"


@pytest.mark.parametrize(
    "key",
    ["marketingName", "osVersionNumber", "reality", "bundleIdentifier", "version", "bundleVersion"],
)
def test_missing_device_key(tmp_path, visit, capsys, key):
    assert record(tmp_path, visit, ios_runner(missing=key)) == 1
    assert key in capsys.readouterr().err
    assert not (tmp_path / "device/ios.json").exists()


@pytest.mark.parametrize("qemu,hardware", [("", ""), ("2", "tokay")])
def test_unknown_android_device(tmp_path, visit, capsys, qemu, hardware):
    assert record(tmp_path, visit, android_runner("test-id", qemu, hardware), "android") == 1
    assert "ro.hardware" in capsys.readouterr().err
    assert not (tmp_path / "device/android.json").exists()


def test_simulator_and_wrong_counts_keep_previous_record(tmp_path, visit, capsys):
    out = tmp_path / "device/ios.json"
    out.parent.mkdir()
    out.write_text("previous")
    assert record(tmp_path, visit, ios_runner("simulator")) == 1
    assert "physical phone" in capsys.readouterr().err
    assert out.read_text() == "previous"
    visit["N"] += 1
    assert record(tmp_path, visit, ios_runner()) == 1
    assert "do not add up" in capsys.readouterr().err
    assert out.read_text() == "previous"


@pytest.mark.parametrize("key", ["workshop_id", "ran_at"])
def test_missing_visit_fact(tmp_path, visit, capsys, key):
    del visit[key]
    assert record(tmp_path, visit, ios_runner()) == 1
    assert key in capsys.readouterr().err
    assert not (tmp_path / "device/ios.json").exists()


def test_no_time_zone(tmp_path, visit, capsys):
    visit["ran_at"] = datetime.fromisoformat(visit["ran_at"]).replace(tzinfo=None).isoformat()
    assert record(tmp_path, visit, ios_runner()) == 1
    assert "time zone" in capsys.readouterr().err
    assert not (tmp_path / "device/ios.json").exists()


def write_events(path, *rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))


@pytest.fixture
def proof(tmp_path, visit):
    with closing(Ledger(tmp_path / "ledger.db", verify_release=verify_draw)) as ledger:
        ledger.pin_recipe("family", A, '{"template":"clean"}')
        ledger.grant(A)
        sent = ready(ledger)
        ledger.send(sent, ledger.authorize(sent, ledger.revision))
        ready(ledger, [])
        ready(ledger)
        withdrawal = ledger.take_back(A)
        (new,) = withdrawal.replacements
        ledger.render(new, draw)
        ledger.collect(new)
        ledger.send(new, ledger.authorize(new, withdrawal.revision))
        counts = ledger.accounting(A, withdrawal.revision)
    events = tmp_path / "takeback/events.jsonl"
    events.parent.mkdir()
    last = dict(
        event="receipt.ready",
        workshop=visit["workshop_id"],
        time=visit["ran_at"],
        asset=A,
        revision=withdrawal.revision,
        status="complete",
    )
    earlier_time = datetime.now(UTC) - timedelta(days=1)
    earlier = last | {"status": "incomplete", "time": earlier_time.isoformat()}
    write_events(events, earlier, {"event": "takeback.resumed"}, last, {"event": "takeback.repeat"})
    return events, last, {key: counts[key] for key in checker.COUNTS}


def extract(folder):
    return subprocess.run(
        [sys.executable, "-I", "-B", ROOT / "scripts/receipt_from_proof.py", folder],
        capture_output=True,
        text=True,
        check=False,
    )


def test_kept_proof_to_device(tmp_path, proof):
    events, last, counts = proof
    result = extract(tmp_path)
    assert result.returncode == 0, result.stderr
    receipt = json.loads(result.stdout)
    assert receipt == {"status": "complete", **counts}
    assert receipt["K"] == receipt["S"] == receipt["U"] == 1
    assert record(tmp_path, receipt, ios_runner(), events=events) == 0
    saved = json.loads((tmp_path / "device/ios.json").read_bytes())
    assert saved["workshop_id"] == last["workshop"]
    stamp = datetime.fromisoformat(last["time"]).astimezone(UTC)
    assert saved["ran_at"] == stamp.strftime("%Y-%m-%dT%H:%M:%SZ")
    assert saved["receipt"] == receipt
    assert hashlib.sha256(events.read_bytes()).hexdigest() in saved["source"]
    assert checker.problems(saved) == []


def test_worker_stdin_needs_only_product_code(tmp_path, proof):
    # The frozen release predates scripts/check_device_run.py.
    checkout = tmp_path / "worker"
    checkout.mkdir()
    (checkout / "services").symlink_to(ROOT / "services", target_is_directory=True)
    events, last, counts = proof
    script = (ROOT / "scripts/receipt_from_proof.py").read_text()
    for status in ("incomplete", "complete"):
        write_events(events, last | {"status": status})
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-", tmp_path],
            input=script,
            cwd=checkout,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout) == {"status": status, **counts}


@pytest.mark.parametrize("key", ["takeback", "status"])
def test_status_mismatch(tmp_path, proof, key, capsys):
    events, last, counts = proof
    write_events(events, last | {"status": "incomplete"})
    assert record(tmp_path, counts | {key: "complete"}, pytest.fail, events=events) == 1
    assert "status" in capsys.readouterr().err
    assert not (tmp_path / "device/ios.json").exists()
    write_events(events, last)
    assert record(tmp_path, counts | {key: "complete"}, ios_runner(), events=events) == 0


@pytest.mark.parametrize(
    "change,reason",
    [
        ("missing", "receipt.ready"),
        ("mixed", "workshop"),
        ("naive", "time zone"),
        ("malformed", "line 2"),
        ("blank", "workshop"),
        ("conflict", "status"),
    ],
)
def test_invalid_events_preserve_record(tmp_path, proof, visit, capsys, change, reason):
    events, last, _ = proof
    if change == "missing":
        write_events(events, {"event": "takeback.committed"})
    elif change == "mixed":
        write_events(events, last | {"workshop": "other"}, last)
    elif change == "malformed":
        write_events(events, last, [])
    elif change == "blank":
        write_events(events, last | {"workshop": " "})
    elif change == "conflict":
        write_events(events, last)
        visit = visit | {"status": "incomplete"}
    else:
        write_events(events, last | {"time": datetime.now().isoformat()})
    out = tmp_path / "device/ios.json"
    out.parent.mkdir()
    out.write_text("previous")
    assert record(tmp_path, visit, pytest.fail, events=events) == 1
    assert reason in capsys.readouterr().err
    assert out.read_text() == "previous"
    write_events(events, last)
    assert record(tmp_path, visit | {"status": "complete"}, ios_runner(), events=events) == 0


def test_events_cannot_be_output(tmp_path, proof, visit, capsys):
    events, _, _ = proof
    out = tmp_path / "device/ios.json"
    out.parent.mkdir()
    out.symlink_to(events)
    assert record(tmp_path, visit, pytest.fail, events=events) == 1
    assert "--out" in capsys.readouterr().err
    assert out.is_symlink()
    runner = android_runner("test-id", "0")
    assert record(tmp_path, visit, runner, "android", events=events) == 0


@pytest.mark.parametrize("change", [{"asset": B}, {"revision": 999}, {"revision": True}])
def test_proof_requires_matching_withdrawal(tmp_path, proof, change):
    events, last, _ = proof
    write_events(events, last | change)
    result = extract(tmp_path)
    assert result.returncode == 1
    assert "withdrawal" in result.stderr and not result.stdout
    write_events(events, last)
    assert extract(tmp_path).returncode == 0
