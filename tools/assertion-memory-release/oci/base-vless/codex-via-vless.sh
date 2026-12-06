#!/bin/sh
set -eu
http_proxy=http://127.0.0.1:18483
https_proxy=$http_proxy
HTTP_PROXY=$http_proxy
HTTPS_PROXY=$http_proxy
NO_PROXY=localhost,127.0.0.1,::1
no_proxy=$NO_PROXY
export http_proxy https_proxy HTTP_PROXY HTTPS_PROXY NO_PROXY no_proxy
unset ALL_PROXY all_proxy
exec /usr/local/bin/codex "$@"
