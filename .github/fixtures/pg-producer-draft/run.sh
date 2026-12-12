#!/usr/bin/env bash
set -euo pipefail
umask 077
d="$(cd "$(dirname "$0")" && pwd -P)"
[[ "${GITHUB_ACTIONS:-}" == 'true' && "${GITHUB_REPOSITORY:-}" == 'Bonzar/craft' ]]
[[ "${GITHUB_RUN_ID:-}" =~ ^[0-9]+$ && "${GITHUB_RUN_ATTEMPT:-}" =~ ^[0-9]+$ ]]
pg="craft-draft-pg-${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}"
img='docker.io/library/postgres@sha256:c7a16500f728a9c09731e772f228ee7a29615585e8019772f05b620522f62d03'
docker pull --platform linux/amd64 "$img"
[[ "$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$img")" == linux/amd64 ]]
cid=''
cleanup() { if [[ -n "$cid" ]]; then docker rm -f -v "$cid" >/dev/null; fi; }
trap cleanup EXIT
cid="$(docker run -d --name "$pg" --pull=never --platform linux/amd64 \
  --network none --ipc private --shm-size 64m --read-only --user postgres:postgres \
  --cap-drop ALL --security-opt no-new-privileges --pids-limit 80 --cpus 2 --memory 600m \
  --tmpfs /var/lib/postgresql/data:rw,noexec,nosuid,nodev,size=160m,mode=1777 \
  --tmpfs /tmp:rw,noexec,nosuid,nodev,size=2m,mode=1777 \
  --entrypoint /bin/sh "$img" -eu -c '
    umask 077
    mkdir /var/lib/postgresql/data/db /tmp/craft-proof
    initdb -D /var/lib/postgresql/data/db -U fixture_admin --auth-local=trust --auth-host=reject --encoding=UTF8 --locale=C --data-checksums
    exec postgres -D /var/lib/postgresql/data/db -c listen_addresses= -c unix_socket_directories=/tmp/craft-proof -c unix_socket_permissions=0700 -p 55432 -c max_connections=12 -c shared_buffers=16MB
  ')"
[[ "$cid" =~ ^[0-9a-f]{64}$ ]]
[[ "$(docker inspect --format '{{.HostConfig.NetworkMode}} {{.HostConfig.ReadonlyRootfs}} {{len .HostConfig.PortBindings}}' "$cid")" == 'none true 0' ]]
sql() {
  docker exec --user postgres:postgres -i "$cid" psql --no-password -X -qAt \
    --host /tmp/craft-proof --port 55432 --username fixture_admin -v ON_ERROR_STOP=1 "$@"
}
ready='false'
for (( i = 0; i < 30; i++ )); do
  if result="$(sql -d postgres -c "SELECT current_user, server_version_num, listen_addresses, data_directory, socket, inet_server_addr() IS NULL FROM (SELECT current_setting('server_version_num') AS server_version_num,current_setting('listen_addresses') AS listen_addresses,current_setting('data_directory') AS data_directory,current_setting('unix_socket_directories') AS socket) c;" 2>/dev/null)" &&
    [[ "$result" == "fixture_admin|170012||/var/lib/postgresql/data/db|/tmp/craft-proof|t" ]]; then ready='true'; break; fi
  sleep 1
done
[[ "$ready" == 'true' ]] || { docker logs --tail 30 "$cid"; exit 1; }
sql -d postgres -c 'CREATE DATABASE assertion_fixture;'
sql -d assertion_fixture <"$d/fixture.sql"
python3 -B "$d/race.py" "$cid"
