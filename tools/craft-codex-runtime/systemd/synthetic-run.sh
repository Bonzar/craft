#!/bin/bash
set -euo pipefail
test "$(id -u)" = 0
test "$(hostname)" = "${EXPECTED_HOST:?exact target required}"
umask 077
stage=$(mktemp -d /opt/craft-native-smoke.XXXXXXXX)
suffix=${stage##*.}
unit=craft-native-smoke-$suffix.service
cleanup() {
    rc=$?
    systemctl stop "$unit" >/dev/null 2>&1 || :
    systemctl reset-failed "$unit" >/dev/null 2>&1 || :
    rm -rf -- "$stage"
    if systemctl is-active --quiet "$unit"; then exit 90; fi
    echo "temporary_unit_and_stage_removed"
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 91' HUP INT TERM
tar --no-same-owner -xf - -C "$stage"
cd "$stage"
. ./vendor.lock
printf '%s  %s\n' "$CODEX_ARCHIVE" codex.tar.gz | sha256sum -c
tar -xOzf codex.tar.gz codex-x86_64-unknown-linux-musl > codex
printf '%s  %s\n' "$CODEX_BINARY" codex | sha256sum -c
src=${BWRAP_SIGNED_INPUTS:?path with InRelease Packages.xz bubblewrap.deb}
for file in InRelease Packages.xz bubblewrap.deb; do
  runuser -u craft-operator -- cat "$src/$file" > "$stage/$file"
done
gpgv --keyring /usr/share/keyrings/ubuntu-archive-keyring.gpg --output "$stage/signed-release" "$stage/InRelease" >/dev/null 2>&1
grep -qx 'Suite: noble-updates' "$stage/signed-release"
digest=$(awk '/^SHA256:/{f=1;next} /^[^ ]/{f=0} f && $3=="main/binary-amd64/Packages.xz"{print $1}' "$stage/signed-release")
printf '%s  %s\n' "$digest" "$stage/Packages.xz" | sha256sum -c
digest=$(xzcat "$stage/Packages.xz" | awk 'BEGIN{RS=""} /(^|\n)Package: bubblewrap\n/ && /(^|\n)Version: 0.9.0-1ubuntu0.3\n/ {n=split($0,a,"\n");for(i=1;i<=n;i++)if(a[i]~/^SHA256: /)print substr(a[i],9)}')
printf '%s  %s\n' "$digest" "$stage/bubblewrap.deb" | sha256sum -c
dpkg-deb --fsys-tarfile "$stage/bubblewrap.deb" | tar -xOf - ./usr/bin/bwrap > "$stage/bwrap"
test "$(sysctl -n kernel.unprivileged_userns_clone)" = 1
test "$(sysctl -n kernel.apparmor_restrict_unprivileged_userns)" = 1
systemctl is-active apparmor
test -d /opt/craft-codex/bin
grep -q '^craft-codex-bwrap (' /sys/kernel/security/apparmor/profiles
install -d -m 0755 fixture-bin
install -m 0750 -o root -g craft-operator bwrap fixture-bin/bwrap
chgrp craft-operator "$stage" codex rpc.py
chmod 0750 "$stage" codex
chmod 0640 rpc.py
install -d -m 0700 -o craft-operator -g craft-operator empty
printf 'nameserver 127.0.0.1\noptions timeout:1 attempts:1\n' > resolv.conf
chmod 0644 resolv.conf
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=fixture.invalid \
  -addext subjectAltName=DNS:fixture.invalid -keyout key.pem -out cert.pem >/dev/null 2>&1
chmod 0644 cert.pem
systemd-run --unit="$unit" --quiet --wait --pipe --collect \
  -p PrivateNetwork=yes -p PrivateMounts=yes -p RuntimeMaxSec=75s -p TimeoutStopSec=5s \
  -p KillMode=control-group -p NoNewPrivileges=yes \
  -p "InaccessiblePaths=-/run/systemd/resolve/io.systemd.Resolve -/run/nscd/socket -/run/dbus/system_bus_socket" \
  -p "BindReadOnlyPaths=$stage/fixture-bin:/opt/craft-codex/bin $stage/resolv.conf:/etc/resolv.conf" \
  /usr/bin/python3 "$stage/synthetic.py" "$stage"
