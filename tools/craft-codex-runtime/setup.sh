#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
usage() {
  echo "usage: setup.sh synthetic OFFICIAL_CODEX_ARCHIVE | setup.sh install --approved-persist" >&2
  exit 64
}
fail() {
  local rc=$?
  printf 'Craft setup failed in stage %s (exit %s)\n' "$phase" "$rc" >&2
  exit "$rc"
}
phase=preflight
trap fail ERR
test "$#" = 2 || usage
test "$(id -u)" = 0
test "$(hostname)" = "${EXPECTED_HOST:?set EXPECTED_HOST}"
case "$1" in
 synthetic)
   test -r "$2"
   : "${BWRAP_SIGNED_INPUTS:?set BWRAP_SIGNED_INPUTS}"
   phase=synthetic-acceptance
   ./systemd/synthetic-payload.sh "$2" | ./systemd/synthetic-run.sh
   printf '%s\n' 'READY: synthetic acceptance passed and cleaned up'
   ;;
 install)
   test "$2" = --approved-persist || usage
   tx=/opt/craft-codex-transaction
   phase=existing-install-check
   if test -f "$tx/committed" && test ! -e "$tx/rolled-back"; then
     (cd / && sha256sum --status -c "$tx/managed.sha256")
     systemctl is-enabled --quiet craft-codex.service
     systemctl is-enabled --quiet craft-vless.service
     systemctl is-active --quiet craft-codex.service
     systemctl is-active --quiet craft-vless.service
     systemctl is-active --quiet apparmor
     test "$(sysctl -n kernel.unprivileged_userns_clone)" = 1
     test "$(sysctl -n kernel.apparmor_restrict_unprivileged_userns)" = 1
     test "$(stat -c '%U:%a' /run/craft-codex-service/client)" = craft-operator:700
     test -S /run/craft-codex-service/client/app-server.sock
     timeout 12 runuser -u craft-operator -- python3 /opt/craft-codex/accept.py initialize
     echo 'READY: managed installation already active'
     exit 0
   fi
   : "${NATIVE_INPUTS:?set NATIVE_INPUTS}" "${CODEX_PROFILE:?set CODEX_PROFILE}"
   phase=install-and-acceptance
   ./systemd/start.sh --approved-new-install
   phase=persist
   sha256sum /etc/systemd/system/{craft-codex,craft-vless}.service \
     /etc/apparmor.d/craft-codex-bwrap /opt/craft-codex/bin/{codex,bwrap,xray} \
     /opt/craft-codex/{relay,accept}.py > "$tx/managed.sha256"
   ./systemd/commit.sh --approved-persist
   rm -f "$tx"/{codex,InRelease,Packages.xz,bubblewrap.deb,signed-release,bwrap}
   echo 'READY: native installation active and enabled'
   ;;
 *) usage;;
esac
