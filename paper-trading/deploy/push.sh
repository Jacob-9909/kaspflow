#!/usr/bin/env bash
# Manually deploy a committed revision to oracle_vm.
set -euo pipefail
cd "$(dirname "$0")/../.."
HOST=${HOST:-oracle_vm}

git archive "${1:-HEAD}:paper-trading" | ssh -T "$HOST" '"$HOME/kaspflow-paper/receive.sh"'
