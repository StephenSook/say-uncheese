#!/usr/bin/env bash
# Run by hand as root with a picture the owner wants to send to Telegram.
set -euo pipefail
[[ $# == 1 ]] && (( EUID == 0 )) || exit 1
exec python3 -I -B "$(dirname "$0")/../tests/live/test_owner_delivery.py" "$1" \
  </etc/say-uncheese/credentials/owner-token
