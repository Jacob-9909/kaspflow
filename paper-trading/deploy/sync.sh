#!/usr/bin/env bash
# Follow the successfully deployed kaspflow revision without touching paper's databases.
set -euo pipefail
REPO=${KASPFLOW_REPO:-/home/ubuntu/kaspflow}
ROOT=${PAPER_ROOT:-/home/ubuntu/kaspflow-paper}
if [ "${PAPER_LOCKED:-0}" != 1 ]; then
  export PAPER_LOCKED=1
  exec python3 "$REPO/paper-trading/deploy/locked.py" --try "$ROOT/.daily.lock" bash "$0" "$@"
fi
cd "$REPO"
revision=$(git rev-parse HEAD)
running=$(python3 -c 'import json, urllib.request; print(json.load(urllib.request.urlopen("http://127.0.0.1:8010/health", timeout=5))["version"])')
[[ "$running" == "${revision:0:7}"* ]] || exit 0
tree=$(git rev-parse HEAD:paper-trading)
marker=$ROOT/.kaspflow-paper-tree
if [[ -f "$marker" && $(cat "$marker") == "$tree" && -f "$ROOT/unified-site/current/index.html" ]]; then
  exit 0
fi
if systemctl is-active --quiet kaspflow-paper-daily.service; then
  echo '모의투자 일일 작업이 끝나면 배포합니다.'
  exit 0
fi
git archive HEAD:paper-trading | bash "$REPO/paper-trading/deploy/receive.sh"
PAPER_ROOT="$ROOT" bash "$ROOT/src/deploy/export-unified.sh"
printf '%s\n' "$tree" > "$marker.tmp"
mv -f "$marker.tmp" "$marker"
