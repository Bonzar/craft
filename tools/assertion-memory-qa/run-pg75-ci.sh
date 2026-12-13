#!/usr/bin/env bash
# One disposable actual PostgreSQL backend; no model or signed deployment inputs.
set -euo pipefail
umask 077
qa=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
payload=$(realpath "${1:?path to extracted immutable Base archive}")
(cd "$payload"; sha256sum --quiet -c SHA256SUMS)
fixture="$qa/fixtures/pg75"
migration_dir="$payload/prototypes/assertion_memory/db_adapters/postgres_migrations"
work=$(mktemp -d)
image=docker.io/library/postgres@sha256:c7a16500f728a9c09731e772f228ee7a29615585e8019772f05b620522f62d03
cid=
cleanup(){
  if [[ -n "$cid" ]]; then docker rm -f -v "$cid" >/dev/null; fi
  rm -rf -- "$work"
}
trap cleanup EXIT
mkdir -m 777 "$work/socket"
docker pull --platform linux/amd64 "$image" >/dev/null
cid=$(docker run -d --pull=never --platform linux/amd64 --network none --ipc private \
  --read-only --user postgres:postgres --pids-limit 80 --cpus 2 --memory 600m \
  --cap-drop ALL --security-opt no-new-privileges \
  --tmpfs /var/lib/postgresql/data:rw,noexec,nosuid,nodev,size=192m,mode=1777 \
  --tmpfs /tmp:rw,noexec,nosuid,nodev,size=8m,mode=1777 \
  --mount "type=bind,source=$work/socket,target=/fixture-socket" \
  --entrypoint /bin/sh "$image" -eu -c '
    initdb -D /var/lib/postgresql/data/db -U postgres --auth-local=trust --auth-host=reject --encoding=UTF8 --locale=C --data-checksums
    exec postgres -D /var/lib/postgresql/data/db -c listen_addresses= -c unix_socket_directories=/fixture-socket -p 5432 -c max_connections=12 -c shared_buffers=16MB
  ')
sql() {
  docker exec --user postgres:postgres -i "$cid" psql -XqAt --no-password \
    -h /fixture-socket -p 5432 -U postgres -v ON_ERROR_STOP=1 "$@"
}
ready=
for ((attempt=0;attempt<30;attempt++)); do
  if ready=$(sql -d postgres -c "SELECT current_setting('server_version_num'), current_setting('listen_addresses'), inet_server_addr() IS NULL" 2>/dev/null) &&
     [[ "$ready" == '170012||t' ]]; then break; fi
  sleep 1
done
[[ "$ready" == '170012||t' ]] || { docker logs --tail 30 "$cid"; exit 1; }
database=assertion_pg75_sol_fixture
sql -d postgres -c "CREATE DATABASE $database"
{
  cat "$fixture/roles.sql" "$fixture/schema.sql"
  for migration in "$migration_dir"/[0-9][0-9][0-9][0-9]_*.sql; do
    filename=${migration##*/}
    step=${filename%%_*}
    version=$((10#$step))
    digest=$(sha256sum "$migration" | cut -d ' ' -f1)
    if [[ "$version" == 73 ]]; then
      cat "$fixture/schema-grants.sql"
      echo 'BEGIN; SET LOCAL ROLE pg72_setup_test; SET LOCAL search_path=pg_catalog,pg_temp;'
    fi
    sed -e 's/@schema@/pg72_data_test/g' -e 's/@stage@/test/g' -e 's/@issuer@/pg72_capture_issuer_test/g' "$migration"
    printf "INSERT INTO pg72_data_test.memory_base_pg_migrations(version,digest) VALUES(%s,'%s');\n" "$version" "$digest"
  done
  echo 'COMMIT;'
  cat "$fixture/review-grants.sql"
  cat "$fixture/worker-grants.sql" "$fixture/native-group-grants.sql"
  cat <<'SQL'
CREATE ROLE pg74_scoped_worker_fixture_test LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
GRANT USAGE ON SCHEMA pg72_data_test TO pg74_scoped_worker_fixture_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.dispatch_scoped_update(text,text,text,text,text,text,text,text,text,jsonb) TO pg74_scoped_worker_fixture_test;
SQL
  ASSERTION_PG72_FIXTURE_RUN=update-contract python3 -B "$qa/pg72_runtime_regression.py" seed legacy_pair
  ASSERTION_PG72_FIXTURE_RUN=update-contract python3 -B "$qa/pg72_runtime_regression.py" seed extra_scope
} | sql -d "$database" > "$work/bootstrap.log"
(
  cd "$payload"
  export PYTHONPATH="$payload:$qa"
  export ASSERTION_PG74_UPDATE_FIXTURE="$work/socket" ASSERTION_PACKAGED_SCOPED_UPDATE=1 ASSERTION_PACKAGED_PG_LEDGER=77
  python3 -B - <<'PY'
from unittest import TextTestRunner, defaultTestLoader
from test_pg74_scoped_scheduler_fixture import ScopedSchedulerFixture


class PackagedPG75(ScopedSchedulerFixture):
    database = 'assertion_pg75_sol_fixture'


result = TextTestRunner(verbosity=2).run(defaultTestLoader.loadTestsFromTestCase(PackagedPG75))
raise SystemExit(0 if result.wasSuccessful() and not result.skipped else 1)
PY
)
