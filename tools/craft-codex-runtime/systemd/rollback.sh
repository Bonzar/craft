set -eu
stage=/opt/craft-codex-transaction
test -e "$stage/armed"
systemctl disable --now craft-codex.service craft-vless.service >/dev/null 2>&1 || :
rm -f /etc/sysctl.d/99-craft-codex-userns.conf
sysctl -w kernel.unprivileged_userns_clone=0
p=/etc/apparmor.d/craft-codex-bwrap
if grep -q '^craft-codex-bwrap (' /sys/kernel/security/apparmor/profiles; then apparmor_parser -KR "$p"; fi
rm -f "$p" /etc/systemd/system/craft-codex.service /etc/systemd/system/craft-vless.service
rm -rf /opt/craft-codex /etc/craft-codex /var/lib/craft-codex
systemctl daemon-reload
test "$(sysctl -n kernel.unprivileged_userns_clone)" = 0
! grep -q '^craft-codex-bwrap (' /sys/kernel/security/apparmor/profiles
touch "$stage/rolled-back"
