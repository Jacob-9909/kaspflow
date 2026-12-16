#!/usr/bin/env bash
# Install outside src and use as the forced command for the GitHub Actions SSH key.
set -euo pipefail
cd "${PAPER_ROOT:-$HOME/kaspflow-paper}"
exec 9>.deploy.lock
flock 9

previous=$(readlink -f src)
release=$(mktemp -d "$PWD/.release.XXXXXXXX")
next_link="$PWD/.src-next"
trap 'rm -f -- "$next_link"; if [[ $(readlink -f src) != "$release" ]]; then rm -rf -- "$release"; fi' EXIT

tar -xf - -C "$release"
(
  cd "$release"
  "$HOME/.local/bin/uv" venv -q --python 3.14
  "$HOME/.local/bin/uv" pip install -q -r requirements.txt
  .venv/bin/python -m unittest discover -s tests -q
)

if systemctl is-active --quiet kaspflow-paper-daily.service; then
  echo 'Retry after kaspflow-paper-daily.service finishes.' >&2
  exit 1
fi
ln -sfn "$release" "$next_link"
if [[ -d src && ! -L src ]]; then
  mv -T src src-before-ci
  if ! mv -Tf "$next_link" src; then
    mv -T src-before-ci src
    exit 1
  fi
else
  mv -Tf "$next_link" src
fi

find . -mindepth 1 -maxdepth 1 -type d -name '.release.*' \
  ! -samefile "$release" ! -path "./${previous##*/}" -mtime +7 -exec rm -rf -- {} +
