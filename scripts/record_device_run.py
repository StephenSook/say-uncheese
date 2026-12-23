"""Record an installed app and the receipt for its visit.

Pass the JSON from receipt_from_proof.py or the workshop receipt API to --receipt.
Pass the same workshop's takeback/events.jsonl to --events. The last receipt.ready
event gives the workshop ID and time. The receipt supplies the counts.
Without --events, include workshop_id and ran_at with a time zone in the receipt.
"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_device_run as checker  # noqa: E402
from receipt_from_proof import last_receipt  # noqa: E402

DEFAULT_DIR = checker.ROOT / "evidence/device"
# ro.hardware on the Android Emulator (goldfish, ranchu) and on Cuttlefish (cutf_cvm).
EMULATOR_HARDWARE = {"goldfish", "ranchu", "cutf_cvm"}


def run(command):
    return subprocess.run(command, check=True, text=True, stdout=subprocess.PIPE).stdout


def android(serial, runner):
    def shell(*args):
        return runner(["adb", "-s", serial, "shell", *args]).strip()

    model = shell("getprop", "ro.product.model")
    release = shell("getprop", "ro.build.version.release")
    if not model or not release:
        raise ValueError("adb did not return both ro.product.model and ro.build.version.release")
    # A phone leaves ro.kernel.qemu unset (a Pixel 10 returned an empty value), so an
    # empty value is not a sign of either. Any emulator marker means a virtual device.
    qemu = shell("getprop", "ro.kernel.qemu")
    boot_qemu = shell("getprop", "ro.boot.qemu")
    hardware = shell("getprop", "ro.hardware")
    emulator = (
        serial.startswith("emulator-") or "1" in (qemu, boot_qemu) or hardware in EMULATOR_HARDWARE
    )
    if emulator:
        physical = False
    elif hardware and qemu in ("", "0") and boot_qemu in ("", "0"):
        physical = True
    else:
        raise ValueError(
            "Cannot determine physical device from serial, ro.kernel.qemu, ro.boot.qemu"
            " and ro.hardware"
        )

    app_id = checker.APP_IDS["android"]
    package = shell("dumpsys", "package", app_id)
    version = re.search(r"(?m)^[ \t]*versionName=([^\r\n]+)", package)
    build = re.search(r"(?m)^[ \t]*versionCode=(\d+)(?=\s|$)", package)
    if not version or version[1].strip() == "null" or not build:
        raise ValueError(f"Missing versionName or versionCode for {app_id}")
    return {
        "device": model,
        "os": f"Android {release}",
        "physical": physical,
        "version": version[1].strip(),
        "build": build[1],
    }


def field(data, key, kind=str):
    value = data.get(key) if isinstance(data, dict) else None
    if not isinstance(value, kind) or (kind is str and not value.strip()):
        raise ValueError(f"Missing or invalid {key}")
    return value


def ios(udid, runner):
    def info(topic, *flags):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / f"{topic}.json"
            command = ["xcrun", "devicectl", "device", "info", topic, "--device", udid]
            runner([*command, *flags, "--json-output", str(path)])
            return field(json.loads(path.read_bytes()), "result", dict)

    details = info("details")
    hardware = field(details, "hardwareProperties", dict)
    properties = field(details, "deviceProperties", dict)
    model = field(hardware, "marketingName")
    release = field(properties, "osVersionNumber")
    reality = field(hardware, "reality")
    apps = field(info("apps", "--include-all-apps"), "apps", list)
    app_id = checker.APP_IDS["ios"]
    matches = [a for a in apps if isinstance(a, dict) and a.get("bundleIdentifier") == app_id]
    if len(matches) != 1:
        raise ValueError(f"Expected one installed app with bundleIdentifier {app_id}")
    return {
        "device": model,
        "os": f"iOS {release}",
        "physical": reality == "physical",
        "version": field(matches[0], "version"),
        "build": field(matches[0], "bundleVersion"),
    }


def visit(path, events=None):
    raw = path.read_bytes()
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("Expected a receipt object")
    status = field(data, "takeback" if "takeback" in data else "status")
    source = f"{path.name} SHA-256 {hashlib.sha256(raw).hexdigest()}"
    if events is None:
        workshop = field(data, "workshop_id")
        time_key = "ran_at"
        timestamp = field(data, time_key)
    else:
        log = events.read_bytes()
        event = last_receipt(log)
        if event["status"] != status or data.get("status", status) != status:
            raise ValueError("receipt.ready status does not match receipt takeback/status")
        workshop = event["workshop"]
        time_key = "time"
        timestamp = field(event, time_key)
        source += f", {events.name} SHA-256 {hashlib.sha256(log).hexdigest()}"
    try:
        stamp = datetime.fromisoformat(timestamp)
        if stamp.tzinfo is None:
            raise ValueError
        utc = stamp.astimezone(UTC)
    except (ValueError, OverflowError) as error:
        raise ValueError(f"Expected ISO 8601 {time_key} with a time zone") from error
    counts = {key: data.get(key) for key in checker.COUNTS}
    return {
        "workshop_id": workshop,
        "ran_at": utc.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "receipt": {"status": status, **counts},
        "source": source,
    }


def main(argv, runner=run):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--platform", required=True, choices=checker.APP_IDS)
    parser.add_argument("--device", required=True, help="adb serial or devicectl UDID")
    parser.add_argument("--receipt", required=True, type=Path)
    parser.add_argument("--events", type=Path, help="Path to takeback/events.jsonl")
    parser.add_argument("--distribution", required=True)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    out = args.out or DEFAULT_DIR / f"{args.platform}.json"
    read_device = ios if args.platform == "ios" else android
    try:
        if out.resolve() == args.receipt.resolve():
            raise ValueError("--out must differ from --receipt")
        if args.events is not None and out.resolve() == args.events.resolve():
            raise ValueError("--out must differ from --events")
        record = {
            "platform": args.platform,
            "app_id": checker.APP_IDS[args.platform],
            "distribution": args.distribution,
            "api_origin": checker.live_origin(checker.ROOT),
            **visit(args.receipt, args.events),
            **read_device(args.device, runner),
        }
        problems = checker.problems(record)
        if problems:
            for problem in problems:
                print(f"FAIL {out}: {problem}", file=sys.stderr)
            return 1
        out.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile("w", dir=out.parent, delete_on_close=False) as tmp:
            json.dump(record, tmp, indent=2)
            tmp.write("\n")
            tmp.close()
            os.replace(tmp.name, out)
    except (KeyError, OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"FAIL {out}: {error}", file=sys.stderr)
        return 1
    print(f"OK {out}: one whole loop recorded")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
