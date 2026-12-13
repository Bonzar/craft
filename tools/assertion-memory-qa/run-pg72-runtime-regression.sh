#!/usr/bin/env bash
# The caller supplies a disposable, pre-provisioned PG72 Docker fixture.
set -euo pipefail
umask 077

image=${1:?sealed OCI image required}
database=${2:?isolated PostgreSQL container required}
volume=${3:?isolated PostgreSQL socket volume required}
report=${4:?report directory required}
mkdir -p "$report"
harness="$(dirname "${BASH_SOURCE[0]}")/pg72_runtime_regression.py"
dkr(){ docker --host=unix:///var/run/docker.sock "$@"; }
[[ "$(dkr inspect --format '{{.HostConfig.NetworkMode}} {{.HostConfig.ReadonlyRootfs}} {{len .HostConfig.PortBindings}}' "$database")" == 'none true 0' ]]
[[ "$(dkr image inspect --format '{{index .Config.Labels "io.craft.scope"}}' "$image")" == 'disconnected-pg-review-no-admission' ]]
run=$(python3 -c 'from secrets import token_hex; print(token_hex(5))')
export ASSERTION_PG72_FIXTURE_RUN=$run
export ASSERTION_RUNTIME_OWNER_PASSWORD
ASSERTION_RUNTIME_OWNER_PASSWORD=$(python3 -c 'from secrets import token_urlsafe; print(token_urlsafe(24))')
export ASSERTION_FIXTURE_OWNER_PASSWORD=$ASSERTION_RUNTIME_OWNER_PASSWORD
current=''
cleanup(){
    if [[ -n "$current" ]]; then
        dkr logs "$current" > "$report/$current.log" 2>&1 || true
        dkr rm -f "$current" >/dev/null 2>&1 || true
    fi
}
trap cleanup EXIT

for mode in variable_held legacy_pair; do
    sub="pg72-runtime-$run-$mode"
    current="craft-$sub"
    python3 -B "$harness" config "$mode" > "$report/$mode.config.json"
    python3 -B "$harness" seed "$mode" |
        dkr exec -i "$database" psql -X -qAt -U postgres -d assertion_final -v ON_ERROR_STOP=1
    dkr exec "$database" install -m 0755 -d "/var/run/postgresql/$sub"
    install_input(){
        dkr exec -i "$database" sh -eu -c 'umask 077; cat > "$1"; chown 10000:10000 "$1"' _ "/var/run/postgresql/$sub/$1"
    }
    install_input base.json < "$report/$mode.config.json"
    install_input harness.py < "$harness"
    python3 - <<'PY' | install_input base-postgres.json
import json
roles = ('capture','capture_issuer','query','query_issuer','maintenance','visual','owner','diagnostic')
print(json.dumps({'stage':'test','connections':{
    role:f'host=/run/pg-fixture port=5432 dbname=assertion_final user=pg72_{role}_test' for role in roles}}))
PY
    options=(--name "$current" --network none --read-only --tmpfs /tmp:rw,mode=1777
        --cap-drop ALL --security-opt no-new-privileges
        --mount "type=volume,source=$volume,target=/run/pg-fixture,readonly"
        --mount "type=volume,source=$volume,volume-subpath=$sub,target=/run/secrets,readonly"
        -e ASSERTION_RUNTIME_CONFIG=/run/secrets/base.json -e ASSERTION_RUNTIME_OWNER_PASSWORD)
    if [[ "$mode" == variable_held ]]; then
        dkr run -d "${options[@]}" "$image" --isolated-postgres >/dev/null
    else
        dkr run -d "${options[@]}" -e PYTHONPATH=/opt/craft/base --entrypoint /usr/local/bin/python3 \
            "$image" -B /run/secrets/harness.py start-scripted "$mode" >/dev/null
    fi
    dkr exec -e ASSERTION_FIXTURE_OWNER_PASSWORD -e ASSERTION_PG72_FIXTURE_RUN -e PYTHONPATH=/opt/craft/base "$current" \
        /usr/local/bin/python3 -B /run/secrets/harness.py verify "$mode" | tee "$report/$mode.runtime.json"
    dkr stop --time=10 "$current" >/dev/null
    [[ "$(dkr inspect --format '{{.State.ExitCode}}' "$current")" == 0 ]]
    cleanup
    current=''
done
