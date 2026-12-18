#!/usr/bin/env bash
# RP16: the core gate refuses gated paths until the core scene verifies (six planted cases).
set -euo pipefail
cd "$(dirname "$0")/../.."
python3 -I scripts/check_core_gate.py --selftest
