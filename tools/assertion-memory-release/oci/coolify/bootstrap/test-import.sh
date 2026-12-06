set -euo pipefail
umask 077
p=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
d=$(mktemp -d "${TMPDIR:-/tmp}/coolify-local-import.XXXXXXXX")
suffix=$(basename "$d" | cut -d. -f2 | tr A-Z a-z)
src="craft-fixture-$suffix"
p1="craft-import-valid-$suffix"
p2="craft-import-dirty-$suffix"
p3="craft-import-rollback-$suffix"
img=postgres@sha256:71280c83ff4f237f613c69f706729310e1ab65f70f6c06824bc53ba6b7480875
cd "$d"
cp "$p/compose.import.yaml" .
cp -r "$p/import" .
dc() { local project=$1; shift; docker compose -f compose.import.yaml -p "$project" "$@"; }
cleanup() {
  for project in "$p1" "$p2" "$p3"; do dc "$project" down -v -t 2 >/dev/null 2>&1 || :; done
  docker rm -fv "$src" >/dev/null 2>&1 || :
  rm -rf "$d"
}
trap cleanup EXIT
docker run -d --network none --name "$src" -e POSTGRES_HOST_AUTH_METHOD=trust -e POSTGRES_DB=coolify "$img" >/dev/null
for i in $(seq 1 30); do docker exec "$src" pg_isready -U postgres -d coolify -h 127.0.0.1 >/dev/null 2>&1 && break; sleep 1; done
docker exec -i "$src" psql -X -v ON_ERROR_STOP=1 -U postgres -d coolify >/dev/null <<'SQL'
CREATE TABLE public.instance_settings (id integer PRIMARY KEY, enabled boolean);
INSERT INTO public.instance_settings VALUES (0,true);
CREATE TABLE public.personal_access_tokens (id integer PRIMARY KEY);
CREATE TABLE public.migrations (id integer PRIMARY KEY);
SQL
docker exec "$src" pg_dump -Fc -U postgres -d coolify > good.dmp
docker exec "$src" psql -X -v ON_ERROR_STOP=1 -U postgres -d coolify -c 'DROP TABLE public.migrations' >/dev/null
docker exec "$src" pg_dump -Fc -U postgres -d coolify > incomplete.dmp
cat >platform.env <<'EOF'
APP_KEY=base64:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=
APP_ID=fixture
APP_URL=http://127.0.0.1:18080
DB_PASSWORD=SyntheticFixtureDbPassword12345
REDIS_PASSWORD=SyntheticFixtureRedisPassword123
PUSHER_APP_ID=fixture
PUSHER_APP_KEY=fixture
PUSHER_APP_SECRET=fixture
EOF
bundle() { cp "$1" instance.dmp; tar -cf restore.tar instance.dmp platform.env; }
db() {
 local project=$1; shift
 dc "$project" exec -T postgres psql -X -v ON_ERROR_STOP=1 -U coolify -d coolify -At "$@"
}
bundle good.dmp
dc "$p1" up -d --wait postgres > p1.log 2>&1 || { tail -20 p1.log; dc "$p1" logs stage; exit 1; }
dc "$p1" run --rm --no-deps restore > restore-a.log 2>&1 &
one=$!
dc "$p1" run --rm --no-deps restore > restore-b.log 2>&1 &
two=$!
wait "$one" || { cat restore-a.log; exit 1; }
wait "$two" || { cat restore-b.log; exit 1; }
test "$(db "$p1" -c 'SELECT enabled FROM instance_settings WHERE id=0')" = t
test "$(db "$p1" -c 'SELECT count(*) FROM craft_coolify_import.receipt')" = 1
db "$p1" -c 'UPDATE instance_settings SET enabled=false' >/dev/null
dc "$p1" run --rm --no-deps restore > repeat.log 2>&1
test "$(db "$p1" -c 'SELECT enabled FROM instance_settings WHERE id=0')" = f
printf '%s\n' 'PASS real pg_restore, two concurrent invocations, persistent receipt, no-op preserves newer data'
bundle incomplete.dmp
if dc "$p1" run --rm --no-deps stage > changed.log 2>&1; then exit 1; fi
printf '%s\n' 'PASS a changed bundle is rejected before staged state changes'
bundle good.dmp
dc "$p2" up -d --wait postgres > p2.log 2>&1 || { tail -20 p2.log; exit 1; }
db "$p2" -c 'CREATE TABLE existing_fixture(id integer); INSERT INTO existing_fixture VALUES (7)' >/dev/null
if dc "$p2" run --rm --no-deps restore > dirty.log 2>&1; then exit 1; fi
test "$(db "$p2" -c 'SELECT id FROM existing_fixture')" = 7
test -z "$(db "$p2" -c "SELECT to_regclass('public.instance_settings')")"
printf '%s\n' 'PASS nonempty database rejected and existing data retained'
bundle incomplete.dmp
dc "$p3" up -d --wait postgres > p3.log 2>&1 || { tail -20 p3.log; exit 1; }
if dc "$p3" run --rm --no-deps restore > rollback.log 2>&1; then exit 1; fi
test -z "$(db "$p3" -c "SELECT to_regclass('public.instance_settings'), to_regclass('craft_coolify_import.receipt')" | tr -d '|')"
printf '%s\n' 'PASS incomplete archive rejected after SQL replay; archive objects and receipt rolled back'
