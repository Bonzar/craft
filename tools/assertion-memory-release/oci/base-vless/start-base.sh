#!/bin/sh
set -eu
if [ "${CRAFT_BASE_VLESS:-0}" != 1 ]; then
    exec python -B -m prototypes.assertion_memory.portable_runtime
fi
profile=/run/craft-private/xray.json
test -r "$profile" && test -s "$profile"
python -c 'import os,stat; s=os.lstat("/run/craft-private/xray.json"); assert stat.S_ISREG(s.st_mode) and not s.st_mode & 0o077' 
python /opt/craft/validate-xray.py "$profile" >/dev/null 2>&1 || {
    echo "Base VLESS profile policy rejected" >&2
    exit 1
}
env -i PATH=/usr/local/bin:/usr/bin:/bin /usr/local/bin/xray run -test -config "$profile" >/dev/null 2>&1 || {
    echo 'Base VLESS profile rejected' >&2
    exit 1
}
env -i PATH=/usr/local/bin:/usr/bin:/bin /usr/local/bin/xray run -config "$profile" >/dev/null 2>&1 &
proxy=$!
base=
cleanup() {
    if [ -n "$base" ]; then kill "$base" 2>/dev/null || true; fi
    kill "$proxy" 2>/dev/null || true
    wait "$proxy" 2>/dev/null || true
}
trap cleanup EXIT
trap 'exit 143' TERM
trap 'exit 130' INT
python - <<'PY'
import socket,time
for attempt in range(25):
    try:
        with socket.create_connection(("127.0.0.1",18483), timeout=.3):
            break
    except OSError:
        time.sleep(.2)
else:
    raise SystemExit("Base VLESS loopback endpoint did not start")
PY
kill -0 "$proxy"
if [ -r /state/owner-password ]; then
    ASSERTION_RUNTIME_OWNER_PASSWORD=$(cat /state/owner-password)
    export ASSERTION_RUNTIME_OWNER_PASSWORD
fi
python -B -m prototypes.assertion_memory.portable_runtime &
base=$!
while kill -0 "$base" 2>/dev/null && kill -0 "$proxy" 2>/dev/null; do sleep 1; done
if ! kill -0 "$proxy" 2>/dev/null; then echo 'Base VLESS exited' >&2; exit 1; fi
wait "$base"
