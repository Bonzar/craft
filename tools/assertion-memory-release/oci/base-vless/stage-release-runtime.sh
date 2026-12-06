#!/bin/sh
set -eu
cd "$(dirname "$0")"
test "$#" -eq 1
case "$1" in /*/context/payload) ;; *) echo 'Pass the release packager absolute payload directory' >&2; exit 1;; esac
test -f "$1/REVISION" && test -f "$1/SHA256SUMS"
dest=$1/craft-vless
test ! -e "$dest"
sh ./fetch.sh
install -d -m 0755 "$dest/vendor"
install -m 0755 ./vendor/codex ./vendor/xray "$dest/vendor/"
install -m 0755 ./start-base.sh ./codex-via-vless.sh "$dest/"
install -m 0644 ./validate-xray.py ./vendor.lock "$dest/"
