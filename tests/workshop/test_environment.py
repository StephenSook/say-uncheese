"""The gateway adapter must preserve the broker's actual observations."""

from services.broker.takeback import Report


def test_broker_outcome():
    from services.workshop.environment import TakeBackOutcome

    events = [{"event": "policy.readback_stale", "helper": "helper-2"}]
    report = Report("asset", True, "incomplete", 7, [], [], events)
    outcome = TakeBackOutcome.from_report(report)
    assert (outcome.status, outcome.revision, outcome.events) == ("incomplete", 7, events)


def test_draft_separates_private_evidence():
    from services.workshop.environment import AccessRequest

    request = AccessRequest("request1", "helper-1", "GET", "example.org", "/p/id", "/a", "digest")
    assert request.public() == {
        "request": "request1",
        "helper": "helper-1",
        "method": "GET",
        "host": "example.org",
        "path": "/p/id",
        "binary": "/a",
    }
