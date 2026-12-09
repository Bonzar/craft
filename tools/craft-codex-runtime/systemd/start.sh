#!/bin/bash
set -euo pipefail
test "${1:-}" = --approved-new-install
test "$(id -u)" = 0
tx=/opt/craft-codex-transaction
test "$(hostname)" = "${EXPECTED_HOST:?}"
cd "$(dirname "$0")"
install -d -m 0700 "$tx"
test -z "$(ls -A "$tx")"
install -m 0600 accept.py relay.py craft-codex.service craft-vless.service install.sh rollback.sh "$tx/"
exec bash "$tx/install.sh"
