#!/usr/bin/env bash
# Provision the previous release with its saved hostname and verify both origins.
set -euo pipefail
[ "$#" -eq 0 ] || { echo "Usage: rollback.sh" >&2; exit 1; }
source "$(dirname "$0")/deploy.sh"
worker rollback
