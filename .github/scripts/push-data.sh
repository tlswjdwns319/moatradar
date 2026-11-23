#!/usr/bin/env bash
set -euo pipefail

for attempt in 1 2 3 4; do
  if git pull --rebase -q origin main && git push; then
    exit 0
  fi
  if [ "$attempt" -lt 4 ]; then
    sleep "$((attempt * 5))"
  fi
done

echo "::error::Data push failed after four attempts; changes were not published." >&2
exit 1
