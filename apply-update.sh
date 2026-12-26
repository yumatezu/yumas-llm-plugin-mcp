#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
[[ $# == 1 && $1 =~ ^[0-9a-f]{40}$ ]] || { echo "Usage: bash apply-update.sh FULL_SHA"; exit 2; }
exec /usr/bin/python3 -I host_update.py --manual "$1"
