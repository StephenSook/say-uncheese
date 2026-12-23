"""The iPhone app ships as iPhone only, held upright.

App Store Connect refused the first upload (ITMS-90474) because the target allowed iPad
and listed no screen orientations. These tests keep the source that builds the uploaded
binary in the shape App Store Connect accepted.
"""

import plistlib
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_target_is_iphone_only():
    project = (ROOT / "ios/project.yml").read_text()
    assert re.findall(r'^\s+TARGETED_DEVICE_FAMILY: "?([\d,]+)"?$', project, re.MULTILINE) == ["1"]


def test_info_plist_lists_portrait_only():
    info = plistlib.loads((ROOT / "ios/SayUncheese/Info.plist").read_bytes())
    assert info["UISupportedInterfaceOrientations"] == ["UIInterfaceOrientationPortrait"]
    assert "UISupportedInterfaceOrientations~ipad" not in info


def test_info_plist_reads_the_build_number_from_the_build_settings():
    """A literal CFBundleVersion kept every archive at build 1 after the build number moved to 2.

    App Store Connect refuses a second upload with a build number it already has.
    """
    info = plistlib.loads((ROOT / "ios/SayUncheese/Info.plist").read_bytes())
    assert info["CFBundleVersion"] == "$(CURRENT_PROJECT_VERSION)"
    assert info["CFBundleShortVersionString"] == "$(MARKETING_VERSION)"
