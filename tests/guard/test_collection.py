from pathlib import Path


def test_ported_case_count(request):
    folder = Path(__file__).parent
    cases = [
        item
        for item in request.session.items
        if item.path.parent == folder
        and not item.get_closest_marker("live")
        and (
            item.path.name in {"test_guard.py", "test_v3.py"}
            or item.name == "test_two_cli_writers_and_restore"
        )
    ]
    assert len(cases) >= 110
