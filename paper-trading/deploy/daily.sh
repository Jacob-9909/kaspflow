#!/usr/bin/env bash
# Runs on oracle_vm from kaspflow-paper-daily.service, after kaspflow's post-close watchlist analysis.
# Settle and decide are idempotent, so a rerun on the same day only repeats the export.
set -u
cd "$(dirname "$0")/.."
ROOT=${PAPER_ROOT:-/home/ubuntu/kaspflow-paper}
if [ "${PAPER_LOCKED:-0}" != 1 ]; then
  export PAPER_LOCKED=1
  exec python3 deploy/locked.py "$ROOT/.daily.lock" bash "$0" "$@"
fi
paper() { .venv/bin/python -m paper --db "$ROOT/paper.db" "$@"; }

status=0
paper settle || status=1
paper decide --watchlist || status=1
# --history fetches prices before each symbol's first decision. If that fails, still publish without it.
if ! bash deploy/export-unified.sh --history; then
  status=1
  bash deploy/export-unified.sh || true
fi
exit $status
