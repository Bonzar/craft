#!/bin/bash
# First installation only. Never replace an existing command or unit.
set -euo pipefail
[[ $EUID == 0 ]]
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
unit=craft-codex-egress
dir=/usr/local/lib/craft-codex
cli=/usr/local/bin/codex
units=/etc/systemd/system
src=/opt/craft-codex/bin
if [[ ${1:-} == rollback ]]; then
    test -f "$dir/.owned"
    if [[ -L $cli && $(readlink "$cli") == "$dir/codex" ]]; then
        unlink "$cli"
    fi
    for suffix in socket service; do
        path="$units/$unit.$suffix"
        if [[ -f $path && ! -L $path ]] && cmp -s "$path" "$dir/$unit.$suffix"; then
            if [[ $suffix == socket ]]; then systemctl disable "$unit.socket"; fi
            systemctl stop "$unit.$suffix"
            if [[ -f $path && ! -L $path ]] && cmp -s "$path" "$dir/$unit.$suffix"; then unlink "$path"; fi
        elif [[ -e $path || -L $path ]]; then
            echo 'Unit changed externally, inspect before continuing' >&2
            exit 1
        fi
    done
    systemctl daemon-reload
    rm -rf -- "$dir"
    exit
fi
[[ $# == 0 ]]
for f in "$dir" "$cli" "$units/$unit."{socket,service} /run/systemd/system/"$unit."{socket,service}; do
    [[ ! -e $f && ! -L $f ]]
done
test -z "$(ss -lntH 'sport = :18485')"
systemctl is-active --quiet craft-vless.service
cd "$(dirname "$0")"
umask 022
mkdir "$dir"
touch "$dir/.owned"
install -m 700 install.sh "$dir/"
trap 'bash "$dir/install.sh" rollback' ERR
install -m 644 proxy.py "$unit.socket" "$unit.service" "$dir/"
install -m 755 codex "$dir/"
install -D -m 755 "$src/codex" "$dir/bin/codex"
install -D -m 755 "$src/bwrap" "$dir/helpers/bwrap"
(
    cd "$dir"
    sha256sum -c <<'SUMS'
046cfe6da4cb02263537141873d63f8a7b457062aabc4a47d99a08c37ccec51b  bin/codex
e318903862396f96de3df57264e0158682b952fd3fb53ac23d876413e7b30f71  helpers/bwrap
SUMS
)
systemd-analyze verify "$dir/$unit.socket" "$dir/$unit.service"
ln -T "$dir/$unit.service" "$units/$unit.service"
ln -T "$dir/$unit.socket" "$units/$unit.socket"
systemctl daemon-reload
systemctl enable --now "$unit.socket"
systemctl start "$unit.service"
systemctl is-active "$unit.socket" "$unit.service"
"$dir/codex" --version
ln -sT "$dir/codex" "$cli"
