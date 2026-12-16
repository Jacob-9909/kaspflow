#!/usr/bin/env bash
# Run on oracle_vm with a terminal: `ssh -t oracle_vm kaspflow-paper/src/deploy/set-vercel-token.sh`.
# Stores VERCEL_TOKEN in ~/kaspflow-paper/.env without echoing it, replacing any earlier value.
set -euo pipefail
umask 077
ENV=/home/ubuntu/kaspflow-paper/.env
read -rsp "VERCEL_TOKEN: " token
echo
if [ -z "$token" ]; then
  echo "빈 값이라 저장하지 않았습니다" >&2
  exit 1
fi
grep -v '^VERCEL_TOKEN=' "$ENV" > "$ENV.tmp" || true
printf 'VERCEL_TOKEN=%s\n' "$token" >> "$ENV.tmp"
mv "$ENV.tmp" "$ENV"
echo "저장 완료"
