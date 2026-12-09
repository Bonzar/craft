#!/bin/sh
set -eu
umask 077
test "$(stat -c '%u:%a' /state)" = 10000:700
test "$(stat -c '%u:%a' /client)" = 10000:700
: "${HTTPS_PROXY:?missing required proxy}"
case "$HTTPS_PROXY" in http://172.31.249.2:18483) ;; *) exit 78 ;; esac
http_proxy=$HTTPS_PROXY https_proxy=$HTTPS_PROXY HTTP_PROXY=$HTTPS_PROXY
NO_PROXY= no_proxy=
export http_proxy https_proxy HTTP_PROXY HTTPS_PROXY NO_PROXY no_proxy
unset ALL_PROXY all_proxy
if [ "${1:-}" = owner-login ] && [ "$#" = 1 ]; then
  test -t 0 && test -t 1
  exec codex login --device-auth
fi
test "$#" = 0
exec codex app-server --listen unix:///client/app-server.sock
