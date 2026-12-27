#!/bin/bash
# Run from the release directory as root. Only new paths in /run.
set -euo pipefail
unit=craft-codex-egress
dir=/usr/local/lib/craft-codex-check
units=/run/systemd/system
if [[ ${1:-} == rollback ]]; then
    test -f "$dir/.owned"
    systemctl stop "$unit.socket" "$unit.service" || true
    rm -f "$units/$unit.socket" "$units/$unit.service"
    systemctl daemon-reload
    rm -rf -- "$dir"
    exit
fi
for f in "$dir" "$units/$unit."{socket,service} /etc/systemd/system/"$unit."{socket,service}; do
    [[ ! -e $f && ! -L $f ]]
done
test -z "$(ss -lntH 'sport = :18485')"
cd "$(dirname "$0")"
umask 022
mkdir "$dir"
touch "$dir/.owned"
install -m 700 check-stage.sh "$dir/"
trap 'bash "$dir/check-stage.sh" rollback' ERR
bash ./configure-home.sh "$dir"
install -m 644 proxy.py "$dir/"
install -m 644 "$unit.socket" "$units/"
sed "s|/usr/local/lib/craft-codex|$dir|g" "$unit.service" > "$units/$unit.service"
sed -e 's|/usr/local/lib/craft-codex/bin/codex|/opt/craft-codex/bin/codex|' -e 's|/usr/local/lib/craft-codex/helpers|/opt/craft-codex/bin|' codex > "$dir/codex"
sed -i "s|os.execve(BINARY,|os.execve('/opt/craft-codex/bin/codex-common',|" "$dir/codex"
chmod 755 "$dir/codex"
systemd-analyze verify "$units/$unit.socket" "$units/$unit.service"
systemctl daemon-reload
systemctl start "$unit.socket" "$unit.service"
systemctl is-active "$unit.socket" "$unit.service"
