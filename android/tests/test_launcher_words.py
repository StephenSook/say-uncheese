"""The launcher should use the same title as the app."""

from pathlib import Path


def test_launcher_title_comes_from_words():
    app = Path(__file__).parents[1] / "app"
    manifest = (app / "src/main/AndroidManifest.xml").read_text()
    assert 'android:label="${appTitle}"' in manifest
    build = (app / "build.gradle.kts").read_text()
    assert "ui/Words.kt" in build
    assert 'manifestPlaceholders["appTitle"]' in build
