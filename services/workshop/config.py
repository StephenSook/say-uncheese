"""Settings shared by the workshop and its environment."""

import math
import os
import re
from dataclasses import dataclass
from ipaddress import IPv4Address
from pathlib import Path
from typing import Self
from urllib.parse import urlsplit

from services.broker.openclaw_profile import ModelRoute, ollama_route
from services.broker.origin import OriginAdmin

_CAPACITY = "Set SAY_UNCHEESE_WORKSHOPS_MAX to a positive whole number."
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

    def __post_init__(self):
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
        return cls(
            _root("SAY_UNCHEESE_ORIGIN_ROOT"),
            os.environ.get("SAY_UNCHEESE_PICTURE_HOST", ""),
            _root("SAY_UNCHEESE_EVIDENCE_ROOT"),
            capacity,
            timeout,
        )


def _address(name: str, default: int) -> tuple[str, int]:
    host = os.environ.get(f"SAY_UNCHEESE_{name}_HOST", "127.0.0.1")
    port = os.environ.get(f"SAY_UNCHEESE_{name}_PORT", str(default))
    if host != "localhost":
        try:
            IPv4Address(host)
        except ValueError:
            raise ValueError(f"Set SAY_UNCHEESE_{name}_HOST to an IPv4 address.") from None
    if not re.fullmatch("[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
        raise ValueError(f"Set SAY_UNCHEESE_{name}_PORT to a valid port.")
    return host, int(port)


def _origin(name: str, default: str = "") -> str:
    value = os.environ.get("SAY_UNCHEESE_" + name, default)
    if name == "PICTURE_ADMIN":
        value = value.removesuffix("/")
    parts = urlsplit(value)
    host = parts.hostname or ""
    label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or parts.username is not None
        or parts.port == 0
        or parts.netloc.endswith(":")
        or value != f"{parts.scheme}://{parts.netloc}"
        or not re.fullmatch(r"[a-zA-Z0-9.\[\]:-]+", parts.netloc)
        or len(host) > 253
        or (":" not in host and not all(re.fullmatch(label, part) for part in host.split(".")))
    ):
        raise ValueError(f"Set SAY_UNCHEESE_{name} to an origin URL.")
    return value


def _admin() -> OriginAdmin:
    name = "SAY_UNCHEESE_PICTURE_ADMIN_TOKEN_FILE"
    url = _origin("PICTURE_ADMIN")
    try:
        path = Path(os.environ.get(name, ""))
        if not path.is_file():
            raise ValueError
        with path.open("rb") as source:
            token = source.read(515).decode("ascii").removesuffix("\n").removesuffix("\r")
    except (ValueError, OSError):
        raise ValueError(f"Set {name} to a readable token file.") from None
    try:
        return OriginAdmin(url, token)
    except ValueError:
        raise ValueError(f"Check SAY_UNCHEESE_PICTURE_ADMIN and {name}.") from None


def _identifier(name: str, default: str = "") -> str:
    value = os.environ.get("SAY_UNCHEESE_" + name, default)
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:@/-]*", value):
        raise ValueError(f"Set SAY_UNCHEESE_{name} to a valid name.")
    return value


@dataclass(frozen=True)
class LiveSettings:
    config: Config
    model: ModelRoute
    image: str
    admin: OriginAdmin
    intake_host: str
    intake_port: int
    api_host: str
    api_port: int
    page_origin: str

    @classmethod
    def from_env(cls) -> Self:
        config = Config.from_env()
        intake_host, intake_port = _address("INTAKE", 8091)
        api_host, api_port = _address("API", 8080)
        return cls(
            config=config,
            model=ollama_route(_identifier("MODEL", ollama_route().model)),
            image=_identifier("IMAGE"),
            admin=_admin(),
            intake_host=intake_host,
            intake_port=intake_port,
            api_host=api_host,
            api_port=api_port,
            page_origin=_origin("PAGE_ORIGIN", f"http://{api_host}:{api_port}"),
        )
