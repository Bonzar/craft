#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
test "$(uname -m)" = x86_64
grep -qx 'VERSION_ID="24.04"' /etc/os-release
test "$(cat /sys/module/apparmor/parameters/enabled)" = Y
test "$(sysctl -n kernel.unprivileged_userns_clone)" = 1
test "$(sysctl -n kernel.apparmor_restrict_unprivileged_userns)" = 1
docker info --format '{{json .SecurityOptions}}' | grep -q '"name=rootless"'
docker compose config --format json | python3 -c '
import json,sys
c=json.load(sys.stdin)
a=c["services"]["codex"]
assert set(a["networks"])=={"backplane"}
assert c["networks"]["backplane"]["internal"] and not c["networks"]["backplane"]["enable_ipv6"]
assert c["networks"]["backplane"]["driver_opts"]["com.docker.network.bridge.gateway_mode_ipv4"]=="isolated"
for s in c["services"].values():
 assert s["user"]=="10000:10000" and s["read_only"]
 assert not any(s.get(k) for k in ("ports","privileged","network_mode","extra_hosts","cap_add"))
 assert s.get("cap_drop")==["ALL"] and s.get("security_opt")==["no-new-privileges:true"]
'
for d in "${CODEX_STATE_DIR:?}" "${CODEX_SOCKET_DIR:?}"; do
  test -d "$d" && test ! -L "$d" && test "$(stat -c %a "$d")" = 700
done
test "$(realpath "$CODEX_STATE_DIR")" != "$(realpath "$CODEX_SOCKET_DIR")"
test -f "${XRAY_CONFIG:?}" && test ! -L "$XRAY_CONFIG" && test "$(stat -c %a "$XRAY_CONFIG")" = 600
python3 image/validate-xray.py "$XRAY_CONFIG"
printf '%s\n' 'Static preflight PASS. Container AppArmor and network isolation still require acceptance.'
