"""The hosted model and its fallbacks, as Requesty model IDs.

Every ID names a host that Requesty's public model list marks as keeping no data
and not training on it. `scripts/check_model_policy.py` checks that list, and the
`live-probe` workflow runs the check on a schedule. Do not add an `nvidia/` ID:
NVIDIA's own API runs under trial terms that forbid production use.

This file uses no imports, so the check can read it without the app's packages.
"""

# NVIDIA Nemotron 3 Ultra on Nebius.
HOSTED_MODEL = "nebius/nvidia/nemotron-3-ultra-550b-a55b"

# The same model on a second host, then a smaller one, then a small fast one.
HOSTED_FALLBACKS = (
    "fireworks/nemotron-3-ultra-nvfp4",
    "deepinfra/nvidia/NVIDIA-Nemotron-3-Super-120B-A12B",
    "fireworks/nemotron-lightning-3.5-30b-a3b",
)
