#!/bin/bash
set -euo pipefail
test "${1:-}" = --approved-persist
test "$(hostname)" = "${EXPECTED_HOST:?}"
tx=/opt/craft-codex-transaction
test -f "$tx/accepted"
test ! -e "$tx/rolled-back"
systemctl is-active craft-codex-rollback.timer
test "$(sysctl -n kernel.unprivileged_userns_clone)" = 1
test "$(sysctl -n kernel.apparmor_restrict_unprivileged_userns)" = 1
systemctl is-active craft-codex.service craft-vless.service apparmor
grep -q '^craft-codex-bwrap (' /sys/kernel/security/apparmor/profiles
test "$(stat -c %U:%G:%a /opt/craft-codex/bin/bwrap)" = root:craft-operator:750
test "$(stat -c %U:%a /run/craft-codex-service/client)" = craft-operator:700
test "$(ss -H -ltn '( sport = :18483 )' | awk '{print $4}')" = 127.0.0.1:18483
test -z "$(ss -H -ltn '( sport = :18484 )')"
test ! -e /etc/sysctl.d/99-craft-codex-userns.conf
trap 'r=$?; if ((r)); then bash "$tx/rollback.sh"; fi; exit "$r"' EXIT
umask 022
(set -C; printf 'kernel.unprivileged_userns_clone = 1\n' > /etc/sysctl.d/99-craft-codex-userns.conf)
systemctl enable craft-vless.service craft-codex.service
systemctl is-enabled craft-vless.service craft-codex.service
touch "$tx/committed"
systemctl stop craft-codex-rollback.timer
