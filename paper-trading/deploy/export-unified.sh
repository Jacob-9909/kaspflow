#!/usr/bin/env bash
# Publish a complete snapshot atomically without changing either ledger.
set -uo pipefail
cd "$(dirname "$0")/.."
ROOT=${PAPER_ROOT:-/home/ubuntu/kaspflow-paper}
UNIFIED=$ROOT/unified-site
[ -f "$ROOT/paper.db" ] || { echo '운영 모의투자 원장이 없습니다.' >&2; exit 1; }
if [ -f "$UNIFIED/current/backtest/index.html" ] && [ ! -f "$ROOT/backtest.db" ]; then
  echo '기존 백테스트 원장이 없습니다.' >&2
  exit 1
fi
mkdir -p "$UNIFIED"
next=$(mktemp -d "$UNIFIED/.site.XXXXXXXX") || exit 1
trap 'rm -rf -- "$next"' EXIT
chmod 755 "$next"
set --
if [ -f "$ROOT/comparison-full.db" ] && [ -f "$ROOT/comparison-core.db" ]; then
  set -- --compare "$ROOT/comparison-full.db" "$ROOT/comparison-core.db"
fi
.venv/bin/python -m paper --db "$ROOT/paper.db" export --out "$next" --base /paper --nav || exit 1
if [ -f "$ROOT/backtest.db" ]; then
  .venv/bin/python -m paper --db "$ROOT/backtest.db" export --out "$next/backtest" --base /paper/backtest --nav "$@" || exit 1
fi
ln -sfn "${next##*/}" "$UNIFIED/.current-next" || exit 1
python3 -c 'import os, sys; os.replace(sys.argv[1], sys.argv[2])' "$UNIFIED/.current-next" "$UNIFIED/current" || exit 1
trap - EXIT
find "$UNIFIED" -maxdepth 1 -type d -name '.site.*' -mtime +7 ! -name "${next##*/}" -exec rm -rf -- {} +
