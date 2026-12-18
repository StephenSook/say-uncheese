"""The public route templates also identify the ApiApp handlers."""

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Route:
    method: str
    path: str
    handler: str
    need: str | None = None

    def match(self, path: str) -> re.Match | None:
        pattern = re.escape(self.path)
        for field in ("id", "card"):
            slot = re.escape("{" + field + "}")
            pattern = pattern.replace(slot, rf"(?P<{field}>[^/]+)")
        return re.fullmatch(pattern, path)


_WORKSHOP = "/v1/workshops/{id}"
ROUTES = (
    Route("POST", "/v1/workshops", "_create"),
    Route("POST", _WORKSHOP + "/picture", "_picture", "visitor"),
    Route("POST", _WORKSHOP + "/grant", "_grant", "visitor"),
    Route("POST", _WORKSHOP + "/takeback", "_take_back", "visitor"),
    Route("GET", _WORKSHOP + "/events", "_events", "visitor"),
    Route("GET", _WORKSHOP + "/cards/{card}", "_card", "visitor"),
    Route("GET", _WORKSHOP + "/receipt", "_receipt", "visitor"),
    Route("GET", "/health", "_health"),
    Route("GET", "/status.json", "_status"),
    Route("GET", "/numbers.json", "_numbers"),
)
