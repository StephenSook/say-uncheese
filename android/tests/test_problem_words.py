"""The API error fallback reaches the screen even without a server hint."""

from pathlib import Path


def test_problem_uses_the_shared_retry_word():
    models = Path(__file__).parents[1] / "app/src/main/java/app/sayuncheese/android/api/Models.kt"
    assert "val fix: String = Words.common.retry" in models.read_text()
