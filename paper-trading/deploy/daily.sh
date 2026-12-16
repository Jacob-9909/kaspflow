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
DB=$ROOT/paper.db
SITE=$ROOT/site
paper() { .venv/bin/python -m paper --db "$DB" "$@"; }

status=0
paper settle || status=1
paper decide --watchlist || status=1
# Do not replace the legacy site if its backtest ledger is missing.
if [ ! -f "$ROOT/backtest.db" ]; then
  echo '백테스트 원장이 없어 화면 배포를 건너뜁니다.' >&2
  exit 1
fi
rm -rf "$SITE"
if [ -f "$ROOT/backtest.db" ]; then
  # The replay ledger is not re-judged daily; it is only re-rendered beside the live one.
  paper export --out "$SITE" --nav --history || exit 1
  set --
  if [ -f "$ROOT/comparison-full.db" ] && [ -f "$ROOT/comparison-core.db" ]; then
    set -- --compare "$ROOT/comparison-full.db" "$ROOT/comparison-core.db"
  fi
  if ! .venv/bin/python -m paper --db "$ROOT/backtest.db" export --out "$SITE/backtest" --base /backtest --nav --history "$@"; then
    status=1
    .venv/bin/python -m paper --db "$ROOT/backtest.db" export --out "$SITE/backtest" --base /backtest --nav || exit 1
  fi
else
  paper export --out "$SITE" --history || exit 1
fi
bash deploy/export-unified.sh || status=1
if [ -n "${VERCEL_TOKEN:-}" ]; then
  .venv/bin/python deploy/publish.py "$SITE" || status=1
else
  echo "VERCEL_TOKEN 없음 · 배포 건너뜀" >&2
fi
exit $status
