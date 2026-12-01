#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if [[ $# -gt 0 && "${1:-}" != -* ]]; then
  LABEL="$1"
  shift
  exec python3 tools/get_muse_cookie.py --label "$LABEL" "$@"
fi

exec python3 tools/get_muse_cookie.py "$@"
