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
        pattern = pattern.replace(re.escape("{id}"), r"(?P<id>[A-Za-z0-9_-]{16,64})")
        pattern = pattern.replace(re.escape("{card}"), r"(?P<card>[A-Za-z0-9_-]{1,64})")
        return re.fullmatch(pattern, path)


_WORKSHOP = "/v1/workshops/{id}"
# Caddy publishes only this list. Owner calls go directly to the local API.
ROUTES = (
    Route("POST", "/v1/workshops", "_create"),
    Route("POST", _WORKSHOP + "/picture", "_picture", "visitor"),
    Route("POST", _WORKSHOP + "/grant", "_grant", "visitor"),
    Route("POST", _WORKSHOP + "/approve", "_approve", "visitor"),
    Route("POST", _WORKSHOP + "/takeback", "_take_back", "takeback"),
    Route("GET", _WORKSHOP + "/events", "_events", "visitor"),
    Route("GET", _WORKSHOP + "/cards/{card}", "_card", "visitor"),
    Route("GET", _WORKSHOP + "/receipt", "_receipt", "visitor"),
    Route("GET", "/health", "_health"),
    Route("GET", "/status.json", "_status"),
    Route("GET", "/numbers.json", "_numbers"),
)
API_ROUTES = (
    *ROUTES,
    Route("POST", "/v1/owner/workshops", "_create_owner", "owner_token"),
    Route("POST", _WORKSHOP + "/photo", "_photo", "owner"),
)
