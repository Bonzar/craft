#!/bin/sh
set -eu
umask 077
mkdir -p /run/sshd /data/coolify
if [ "${RESTORED_SIDECAR:-}" = 1 ]; then
    test -s /bundle-stage/ready/target-host && test -s /bundle-stage/ready/target-client.pub
    install -m 0600 /bundle-stage/ready/target-host /identity/host
    install -m 0600 /bundle-stage/ready/target-client.pub /identity/client.pub
    ssh-keygen -y -f /identity/host > /identity/host.pub
elif [ ! -e /identity/host ]; then
    ssh-keygen -q -t ed25519 -N "" -f /identity/host
    ssh-keygen -q -t ed25519 -N "" -f /identity/client
fi
test -s /identity/host.pub && test -s /identity/client.pub
printf 'restrict,from="172.29.211.10" %s\n' "$(cat /identity/client.pub)" > /identity/authorized_keys
cat >/run/sshd/fixture.conf <<'CONF'
Port 22225
AddressFamily inet
ListenAddress 0.0.0.0
HostKey /identity/host
AuthorizedKeysFile /identity/authorized_keys
PermitRootLogin prohibit-password
AuthenticationMethods publickey
PubkeyAuthentication yes
PasswordAuthentication no
PermitEmptyPasswords no
KbdInteractiveAuthentication no
DisableForwarding yes
PermitTTY no
UsePAM no
CONF
exec /usr/sbin/sshd -D -e -f /run/sshd/fixture.conf
