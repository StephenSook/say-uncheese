"""Settings shared by the workshop and its environment."""

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Config:
    origin_root: Path
    picture_host: str
    evidence_root: Path
    workshops_max: int = 1
    approval_timeout: float = 120.0
