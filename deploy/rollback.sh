#!/usr/bin/env bash
# Restore the previous release over IAP and verify both running origins.
set -euo pipefail
[ "$#" -eq 0 ] || { echo "Usage: rollback.sh" >&2; exit 1; }
source "$(dirname "$0")/deploy.sh"
worker rollback
