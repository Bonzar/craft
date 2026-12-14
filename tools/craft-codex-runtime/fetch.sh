#!/bin/sh
set -eu
cd "$(dirname "$0")"
. ./image/vendor.lock
umask 077
d=$(mktemp -d)
trap 'rm -rf "$d"' EXIT
curl --proto '=https' --proto-redir '=https' -fLsS --max-time 180 -o "$d/codex.tar.gz" https://github.com/openai/codex/releases/download/rust-v0.172.0-alpha.2/codex-x86_64-unknown-linux-musl.tar.gz
curl --proto '=https' --proto-redir '=https' -fLsS --max-time 180 -o "$d/xray.zip" https://github.com/XTLS/Xray-core/releases/download/v25.9.11/Xray-linux-64.zip
printf '%s  %s\n' "$CODEX_ARCHIVE" "$d/codex.tar.gz" "$XRAY_ARCHIVE" "$d/xray.zip" | sha256sum -c
tar -xOzf "$d/codex.tar.gz" codex-x86_64-unknown-linux-musl > "$d/codex"
unzip -p "$d/xray.zip" xray > "$d/xray"
printf '%s  %s\n' "$CODEX_BINARY" "$d/codex" "$XRAY_BINARY" "$d/xray" | sha256sum -c
install -d image/vendor
install -m 0755 "$d/codex" "$d/xray" image/vendor/
