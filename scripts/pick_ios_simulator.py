"""Print the UDID of an available iPhone simulator whose runtime matches the selected Xcode SDK."""

import json
import subprocess
import sys


def run(*args: str) -> str:
    return subprocess.run(list(args), capture_output=True, text=True, check=True).stdout


def main() -> int:
    sdk = run("xcrun", "--sdk", "iphonesimulator", "--show-sdk-version").strip()
    key = "com.apple.CoreSimulator.SimRuntime.iOS-" + sdk.replace(".", "-")
    devices = json.loads(run("xcrun", "simctl", "list", "devices", "available", "-j"))["devices"]
    for runtime in [key, *sorted(r for r in devices if r.startswith(key + "-"))]:
        for device in devices.get(runtime, []):
            if device["name"].startswith("iPhone"):
                print(device["udid"])
                print(f"{runtime} {device['name']}", file=sys.stderr)
                return 0
    print(f"no available iPhone simulator for iOS {sdk}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
