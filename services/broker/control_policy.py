"""The control rule the evals add to a helper base policy.

OS04 (`eval/run_cut_pair.py`) and the core scene room (`services/workshop/live.py`,
only when the eval writes `core-scene.yaml` into that room) both use it. Ordinary rooms
never do. It lives in the product tree so the worker never imports eval code.
"""

from pathlib import Path


class PolicyError(ValueError):
    """The base policy or the background host cannot take the control rule."""


CONTROL_RULE = """\
  # Eval only (OS04 and the core scene room the eval opts in to, never an ordinary room):
  # the control download from the sandbox's Python to the background host, so a push
  # shows it cuts the picture and not this one.
  background_control:
    name: background_control
    endpoints:
      - host: {host}
        port: 443
        protocol: rest
        enforcement: enforce
        rules:
          - allow:
              method: GET
              path: /b/*
    binaries:
      - path: /usr/bin/python3.12
"""


def control_policy(base: Path, background_host: str, out: Path) -> Path:
    """The helper base policy plus the control rule, written to `out`."""
    text = Path(base).read_text()
    if not text.rstrip().endswith("card-worker") or "network_policies:" not in text:
        raise PolicyError("the base policy no longer ends with the card_intake rule; update OS04")
    host = background_host.strip().lower()
    if not host or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789.-" for c in host):
        raise PolicyError("the background host must be a plain DNS name")
    Path(out).write_text(text.rstrip("\n") + "\n" + CONTROL_RULE.format(host=host))
    return Path(out)
