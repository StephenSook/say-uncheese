"""Release builds of both phone apps use the live page's API. Other builds reach no server."""

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LIVE = tomllib.loads((ROOT / "deploy/front.toml").read_text())["api_origin"]


def ios_address(configuration):
    project = (ROOT / "ios/project.yml").read_text()
    [name] = re.findall(rf"^      {configuration}: (Config/\w+\.xcconfig)$", project, re.MULTILINE)
    text = (ROOT / "ios" / name).read_text()
    [value] = re.findall(r"^API_BASE_URL = (.+)$", text, re.MULTILINE)
    assert "//" not in value, "xcconfig reads // as a comment"
    return value.replace("$()", "")


def test_ios_release_is_live_and_debug_reaches_nothing():
    assert ios_address("Release") == LIVE
    assert ios_address("Debug") == "https://say-uncheese.invalid"


def test_android_release_reads_the_same_file():
    build = (ROOT / "android/app/build.gradle.kts").read_text()
    assert build.count('"API_BASE_URL"') == 2
    default, kinds = build.split("buildTypes {")
    [release] = re.findall(r"release \{(.+?)\n        \}", kinds, re.DOTALL)
    assert '${chosenUrl ?: "https://say-uncheese.invalid"}' in default
    assert "${chosenUrl ?: liveUrl}" in release
    # Gradle takes the address from the file that the web page uses, with this pattern.
    [pattern] = re.findall(r'val liveUrl = Regex\("""(.+?)"""\)', default)
    assert 'file("../deploy/front.toml")' in default
    assert re.findall(pattern, (ROOT / "deploy/front.toml").read_text()) == [LIVE]
