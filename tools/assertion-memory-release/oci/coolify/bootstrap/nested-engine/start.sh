#!/bin/sh
set -eu
umask 077
mkdir -p /run/sshd /data/coolify
for name in host client; do
    if [ ! -s "/identity/$name" ]; then
        ssh-keygen -q -t ed25519 -N '' -f "/identity/$name"
    fi
done
printf 'restrict,from="172.29.211.10" %s\n' "$(cat /identity/client.pub)" > /identity/authorized_keys
install -m 0600 /identity/client /commission-key/client
install -m 0644 /identity/host.pub /commission-key/host.pub
/usr/sbin/sshd -f /dev/null -p 22225 -h /identity/host \
    -o ListenAddress=172.29.211.12 -o AuthorizedKeysFile=/identity/authorized_keys \
    -o PermitRootLogin=prohibit-password -o AuthenticationMethods=publickey \
    -o PasswordAuthentication=no -o KbdInteractiveAuthentication=no -o DisableForwarding=yes -o PermitTTY=no
exec dockerd --host=unix:///var/run/docker.sock --storage-driver=vfs --feature=containerd-snapshotter=false
