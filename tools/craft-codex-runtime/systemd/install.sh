set -euo pipefail
umask 077
stage=/opt/craft-codex-transaction
test "$(hostname)" = "${EXPECTED_HOST:?set exact target hostname}"
: "${NATIVE_INPUTS:?root-owned private inputs}" "${CODEX_PROFILE:?owner-only profile path}"
export NATIVE_INPUTS CODEX_PROFILE
test "$(stat -c %u:%a "$NATIVE_INPUTS")" = 0:700
test "$(sysctl -n kernel.unprivileged_userns_clone)" = 0
test "$(sysctl -n kernel.apparmor_restrict_unprivileged_userns)" = 1
test "$(systemctl is-active apparmor)" = active
for p in /opt/craft-codex /etc/craft-codex /var/lib/craft-codex /etc/apparmor.d/craft-codex-bwrap /etc/sysctl.d/99-craft-codex-userns.conf /etc/systemd/system/{craft-codex,craft-vless}.service; do
  test ! -e "$p" && test ! -L "$p"
  printf 'absent %s\n' "$p"
done > "$stage/baseline"
test -z "$(ss -H -ltn '( sport = :18483 )')"
! grep -q '^craft-codex-bwrap (' /sys/kernel/security/apparmor/profiles
src="$NATIVE_INPUTS"
for file in InRelease Packages.xz bubblewrap.deb; do
  install -m 0600 "$src/$file" "$stage/$file"
done
gpgv --keyring /usr/share/keyrings/ubuntu-archive-keyring.gpg --output "$stage/signed-release" "$stage/InRelease" >/dev/null 2>&1
grep -qx 'Suite: noble-updates' "$stage/signed-release"
digest=$(awk '/^SHA256:/{f=1;next} /^[^ ]/{f=0} f && $3=="main/binary-amd64/Packages.xz"{print $1}' "$stage/signed-release")
printf '%s  %s\n' "$digest" "$stage/Packages.xz" | sha256sum -c
digest=$(xzcat "$stage/Packages.xz" | awk 'BEGIN{RS=""} /(^|\n)Package: bubblewrap\n/ && /(^|\n)Version: 0.9.0-1ubuntu0.3\n/ {n=split($0,a,"\n");for(i=1;i<=n;i++)if(a[i]~/^SHA256: /)print substr(a[i],9)}')
printf '%s  %s\n' "$digest" "$stage/bubblewrap.deb" | sha256sum -c
dpkg-deb --fsys-tarfile "$stage/bubblewrap.deb" | tar -xOf - ./usr/bin/bwrap > "$stage/bwrap"
cat > "$stage/apparmor" <<'PROFILE'
abi <abi/4.0>,
include <tunables/global>
profile craft-codex-bwrap /opt/craft-codex/bin/bwrap flags=(unconfined) {
  userns,
}
PROFILE
apparmor_parser -QK "$stage/apparmor"
systemd-run --quiet --on-active=2s --timer-property=AccuracySec=100ms --unit=craft-codex-rollback-proof /usr/bin/touch "$stage/watchdog-proof"
for i in $(seq 1 30); do if test -O "$stage/watchdog-proof"; then break; fi; sleep .2; done
test -O "$stage/watchdog-proof"
touch "$stage/armed"
systemd-run --quiet --on-active=170s --timer-property=AccuracySec=100ms --unit=craft-codex-rollback /bin/bash "$stage/rollback.sh"
systemctl is-active craft-codex-rollback.timer
trap 'rc=$?; if (( rc )); then bash "$stage/rollback.sh"; fi; exit "$rc"' EXIT
trap 'exit 91' HUP INT TERM
install -d -m 0755 /opt/craft-codex /opt/craft-codex/bin /var/lib/craft-codex
install -d -m 0700 /etc/craft-codex
install -d -m 0700 -o craft-operator -g craft-operator /var/lib/craft-codex/work
install -o root -g craft-operator -m 0750 "$stage/bwrap" /opt/craft-codex/bin/bwrap
install -m 0644 "$stage/apparmor" /etc/apparmor.d/craft-codex-bwrap
install -m 0644 "$stage/relay.py" /opt/craft-codex/relay.py
install -m 0644 "$stage/accept.py" /opt/craft-codex/accept.py
python3 - <<'PY'
import hashlib, json, os, pathlib, subprocess, urllib.parse
base=pathlib.Path(os.environ['NATIVE_INPUTS'])
profile=pathlib.Path(os.environ['CODEX_PROFILE']).resolve(strict=True)
assert not profile.is_symlink() and profile.stat().st_mode & 0o777 == 0o700
assert profile.owner()=='craft-operator'
stage=pathlib.Path('/opt/craft-codex-transaction')
codex=stage/'codex'
subprocess.run(['install','-m','0600',str(base/'codex'),str(codex)],check=True)
def sha(p):
    with p.open('rb') as f: return hashlib.file_digest(f,'sha256').hexdigest()
assert sha(codex)=='b8c20a7af7f4608bd02dea61981fa42de10e49101ae19bfa9bff1ed6bc400ec0'
source=base/'candidate.json'
xray=source.with_name('xray')
assert sha(xray)=='38ca0ac44c3cda533cff777af9631af8eeb6318338b97e25c92bb20eb57b68db'
subprocess.run(['install','-o','root','-g','craft-operator','-m','0750',str(codex),'/opt/craft-codex/bin/codex'],check=True)
subprocess.run(['install','-m','0755',str(xray),'/opt/craft-codex/bin/xray'],check=True)
cfg=json.loads(source.read_bytes())
assert [o['protocol'] for o in cfg['outbounds']]==['blackhole','vless']
[inbound]=cfg['inbounds']
assert inbound['listen']=='127.0.0.1' and inbound['protocol']=='http'
inbound['port']=18483
[a]=inbound['settings']['accounts']
q=urllib.parse.quote
proxy='http://'+q(a['user'],safe='')+':'+q(a['pass'],safe='')+'@127.0.0.1:18484'
d=pathlib.Path('/etc/craft-codex')
(d/'proxy-url').write_text(proxy+'\n')
(d/'profile-path').write_text(str(profile)+'\n')
cfg['routing']={'domainStrategy':'AsIs','rules':[{'type':'field','inboundTag':[inbound['tag']],
    'domain':['full:chatgpt.com','full:auth.openai.com','full:www.cloudflare.com'],'port':'443','outboundTag':'selected'}]}
cfg['log']={'loglevel':'none'}
(d/'xray.json').write_text(json.dumps(cfg))
print('binary_integrity_ok; secret_source_loaded')
PY
for name in craft-codex craft-vless; do install -m 0644 "$stage/$name.service" "/etc/systemd/system/$name.service"; done
systemd-analyze verify /etc/systemd/system/craft-codex.service /etc/systemd/system/craft-vless.service
systemctl daemon-reload
apparmor_parser -aK /etc/apparmor.d/craft-codex-bwrap
sysctl -w kernel.unprivileged_userns_clone=1
systemctl start craft-codex.service
socket=/run/craft-codex-service/client/app-server.sock
waitsock() { for i in $(seq 1 35); do if test -S "$socket"; then return; fi; sleep .2; done; return 1; }
accept() { timeout -k 2 "$1" runuser -u craft-operator -- env -i PATH=/usr/bin:/bin HOME=/var/lib/craft-codex/work python3 /opt/craft-codex/accept.py "$2"; }
waitsock
accept 16 on
accept 45 model
systemctl stop craft-vless.service
accept 15 off
systemctl start craft-vless.service
systemctl restart craft-codex.service
waitsock
accept 16 on
test "$(stat -c %U:%a /run/craft-codex-service/client)" = craft-operator:700
test "$(sysctl -n kernel.apparmor_restrict_unprivileged_userns)" = 1
systemctl is-active apparmor craft-vless.service craft-codex.service
touch "$stage/accepted"
