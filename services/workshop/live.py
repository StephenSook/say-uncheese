"""Run one visitor's workshop against the guarded OpenShell gateway."""

import math
from dataclasses import dataclass

from services.broker.origin import OriginAdmin, OriginError, OriginTimeout


@dataclass(frozen=True)
class OriginPicture:
    admin: OriginAdmin

    def takeback(self, asset_id: str) -> None:
        self.admin.takeback(asset_id)

    def purge(self, asset_id: str, *, timeout: float) -> None:
        if not math.isfinite(timeout) or timeout <= 0:
            raise TimeoutError("No time left for deletion")
        try:
            self.admin.purge(asset_id, timeout=timeout)
        except OriginTimeout:
            # Only an expired budget before dispatch proves that nothing ran.
            # Retain the broker's intent so a retry repeats the idempotent POST.
            raise OriginError("Purge outcome unknown") from None
