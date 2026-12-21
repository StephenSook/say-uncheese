"""Settings shared by the workshop and its environment."""

import math
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Self

_CAPACITY = "Set SAY_UNCHEESE_WORKSHOPS_MAX to a positive whole number."
_IDLE = "Set SAY_UNCHEESE_IDLE_SECONDS to a whole number from 60 to 1800."
_READY = "Set SAY_UNCHEESE_READY_ROOM to 0 or 1."
_AGE = "Set SAY_UNCHEESE_READY_ROOM_SECONDS to a whole number from 600 to 86400."
_TIMEOUT = "Set SAY_UNCHEESE_APPROVAL_TIMEOUT to a positive, finite number of seconds."


def _root(name: str) -> Path:
    value = os.environ.get(name, "")
    path = Path(value)
    if not value.strip() or any(p.exists() and not p.is_dir() for p in (path, *path.parents)):
        raise ValueError(f"Set {name} to a directory path.")
    return path


@dataclass(frozen=True)
class Config:
    origin_root: Path
    picture_host: str
    evidence_root: Path
    workshops_max: int = 1
    approval_timeout: float = 120.0
    idle_seconds: int = 120
    ready_room: bool = False
    ready_room_seconds: int = 21600

    def __post_init__(self):
        protected = (Path(__file__).resolve().parents[2], Path.home().resolve())
        for field in ("origin_root", "evidence_root"):
            root = getattr(self, field).resolve()
            if any(root.is_relative_to(p) or p.is_relative_to(root) for p in protected):
                raise ValueError(
                    f"Set SAY_UNCHEESE_{field.upper()} to a tree separate from HOME and the repo."
                )
            object.__setattr__(self, field, root)

        # Match the public DNS names accepted by the broker's Approver.
        host = self.picture_host
        label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
        if (
            len(host) > 253
            or "." not in host
            or not all(re.fullmatch(label, part) for part in host.split("."))
            or host.endswith((".local", ".internal"))
            or host == "metadata.goog"
            or re.fullmatch(r"(?:0x[0-9a-f]+|[0-9]+)(?:\.(?:0x[0-9a-f]+|[0-9]+))*", host)
        ):
            raise ValueError("Set SAY_UNCHEESE_PICTURE_HOST to a lowercase public DNS name.")
        if type(self.workshops_max) is not int or self.workshops_max <= 0:
            raise ValueError(_CAPACITY)
        if type(self.idle_seconds) is not int or not 60 <= self.idle_seconds <= 1800:
            raise ValueError(_IDLE)
        if type(self.ready_room) is not bool:
            raise ValueError(_READY)
        if type(self.ready_room_seconds) is not int or not 600 <= self.ready_room_seconds <= 86400:
            raise ValueError(_AGE)
        if not math.isfinite(self.approval_timeout) or self.approval_timeout <= 0:
            raise ValueError(_TIMEOUT)

    @classmethod
    def from_env(cls) -> Self:
        """Read the origin, evidence and approval settings without opening any files."""
        try:
            capacity = int(os.environ.get("SAY_UNCHEESE_WORKSHOPS_MAX", cls.workshops_max))
        except ValueError:
            raise ValueError(_CAPACITY) from None
        try:
            timeout = float(os.environ.get("SAY_UNCHEESE_APPROVAL_TIMEOUT", cls.approval_timeout))
        except ValueError:
            raise ValueError(_TIMEOUT) from None
        idle = os.environ.get("SAY_UNCHEESE_IDLE_SECONDS", str(cls.idle_seconds))
        if not re.fullmatch(r"[0-9]{1,4}", idle):
            raise ValueError(_IDLE)
        ready = os.environ.get("SAY_UNCHEESE_READY_ROOM", "0")
        if ready not in ("0", "1"):
            raise ValueError(_READY)
        age = os.environ.get("SAY_UNCHEESE_READY_ROOM_SECONDS", str(cls.ready_room_seconds))
        if not re.fullmatch(r"[0-9]{1,5}", age):
            raise ValueError(_AGE)
        origin = _root("SAY_UNCHEESE_ORIGIN_ROOT").resolve()
        evidence = _root("SAY_UNCHEESE_EVIDENCE_ROOT").resolve()
        if origin.is_relative_to(evidence) or evidence.is_relative_to(origin):
            raise ValueError(
                "Set SAY_UNCHEESE_ORIGIN_ROOT and SAY_UNCHEESE_EVIDENCE_ROOT to separate trees."
            )
        return cls(
            origin,
            os.environ.get("SAY_UNCHEESE_PICTURE_HOST", ""),
            evidence,
            capacity,
            timeout,
            int(idle),
            ready == "1",
            int(age),
        )
