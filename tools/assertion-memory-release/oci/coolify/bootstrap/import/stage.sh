#!/bin/sh
set -eu
umask 077
fail() { echo "Coolify import: invalid or different bundle (${phase:-input})" >&2; exit 1; }
trap 'fail' HUP INT TERM
bundle=/bundle.tar
[ -f "$bundle" ] && [ "$(stat -c %a "$bundle")" = 600 ] || fail
stage=$(mktemp -d /stage/.extract.XXXXXX)
trap 'rm -rf "$stage"' EXIT
cp "$bundle" "$stage/input.tar" 2>/dev/null || fail
bundle=$stage/input.tar
phase=members
members=$(tar -tf "$bundle" 2>/dev/null) || fail
expected=$(printf '%s\n' instance.dmp platform.env)
if [ "${HOSTED_SIDECAR_BUNDLE:-}" = 1 ]; then
    expected=$(printf '%s\n' instance.dmp platform.env target-client.pub target-host)
fi
[ "$(printf '%s\n' "$members" | LC_ALL=C sort)" = "$expected" ] || fail
digest=$(sha256sum < "$bundle")
digest=${digest%% *}
if [ -f /stage/ready/digest ]; then
    [ "$(cat /stage/ready/digest)" = "$digest" ] || fail
    exit 0
fi
mkdir -m 0755 "$stage/runtime"
tar -xOf "$bundle" platform.env > "$stage/runtime/settings" 2>/dev/null || fail
tar -xOf "$bundle" instance.dmp > "$stage/instance.dmp" 2>/dev/null || fail
[ -s "$stage/instance.dmp" ] || fail
if [ "${HOSTED_SIDECAR_BUNDLE:-}" = 1 ]; then
    tar -xOf "$bundle" target-host > "$stage/target-host" 2>/dev/null || fail
    tar -xOf "$bundle" target-client.pub > "$stage/target-client.pub" 2>/dev/null || fail
    [ -s "$stage/target-host" ] && [ -s "$stage/target-client.pub" ] || fail
fi
[ "$(wc -c < "$stage/runtime/settings")" -le 4096 ] || fail
phase=settings
LC_ALL=C awk -F= '
BEGIN {
    n=split("APP_KEY APP_ID APP_URL DB_PASSWORD REDIS_PASSWORD PUSHER_APP_ID PUSHER_APP_KEY PUSHER_APP_SECRET", fields, " ")
    for (i=1;i<=n;i++) allowed[fields[i]]=1
}
!($1 in allowed) || seen[$1]++ || $0 !~ /^[A-Z_]+=[A-Za-z0-9_.:@+\/!=-]+$/ {bad=1}
END {exit (bad || NR!=n)}
' "$stage/runtime/settings" || fail
phase=key
. "$stage/runtime/settings"
printf '%s\n' "$APP_KEY" | grep -Eq '^base64:[A-Za-z0-9+/]{43}=$' || fail
case "$APP_URL" in http://127.0.0.1:*) ;; https://*) ;; *) fail ;; esac
[ "${#DB_PASSWORD}" -ge 24 ] && [ "${#REDIS_PASSWORD}" -ge 24 ] || fail
printf '%s\n' "$DB_PASSWORD" > "$stage/postgres-password"
printf '%s\n' "$REDIS_PASSWORD" > "$stage/redis-password"
printf '%s\n' "$digest" > "$stage/digest"
rm -f "$bundle"
chown 9999:9999 "$stage/runtime/settings"
chmod 0755 "$stage"
# Atomic directory publication. -T prevents a race from nesting a second tree.
phase=publish
if ! mv -T "$stage" /stage/ready 2>/dev/null; then
    [ -f /stage/ready/digest ] && [ "$(cat /stage/ready/digest)" = "$digest" ] || fail
fi
