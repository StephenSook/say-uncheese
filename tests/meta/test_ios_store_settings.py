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
