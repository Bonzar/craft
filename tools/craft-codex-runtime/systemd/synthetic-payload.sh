#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
d=$(mktemp -d)
trap 'rm -rf "$d"' EXIT
. image/vendor.lock
if [ "$#" = 1 ]; then
  cp -- "$1" "$d/codex.tar.gz"
else
  test "$#" = 0
  curl --proto '=https' --proto-redir '=https' -fLsS --max-time 180 -o "$d/codex.tar.gz" \
    https://github.com/openai/codex/releases/download/rust-v0.172.0-alpha.2/codex-x86_64-unknown-linux-musl.tar.gz
fi
printf '%s  %s\n' "$CODEX_ARCHIVE" "$d/codex.tar.gz" | sha256sum -c >&2
cp systemd/synthetic.py "$d/"
cp systemd/synthetic-rpc.py "$d/rpc.py"
cp image/vendor.lock "$d/"
tar -C "$d" -cf - codex.tar.gz synthetic.py rpc.py vendor.lock
