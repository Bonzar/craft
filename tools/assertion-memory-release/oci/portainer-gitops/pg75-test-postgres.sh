# Fixed command for the pinned PostgreSQL image and the two dedicated volumes.
set -eu
umask 077
data=/var/lib/postgresql/data
socket=/run/craft-base-postgres
if [ "$(id -u)" = 0 ]; then
  chown postgres:postgres "$data" "$socket"
  chmod 700 "$data"
  chmod 755 "$socket"
  exec gosu postgres /bin/sh -ec "$1"
fi
if [ ! -f "$data/PG_VERSION" ]; then
  initdb --pgdata="$data" --username=postgres --encoding=UTF8 --locale=C --auth-local=peer --auth-host=reject
fi
[ "$(cat "$data/PG_VERSION")" = 17 ]
# Never accept TCP or peer fallback for the application roles.
printf '%s\n' 'local all postgres peer map=baseinit' 'local all all scram-sha-256' > "$data/base-test-hba.conf"
printf '%s\n' 'baseinit postgres postgres' 'baseinit root postgres' > "$data/base-test-ident.conf"
exec postgres -D "$data" -c listen_addresses= -c "unix_socket_directories=$socket" \
  -c unix_socket_permissions=0777 -c "hba_file=$data/base-test-hba.conf" \
  -c "ident_file=$data/base-test-ident.conf" -c password_encryption=scram-sha-256 -c log_statement=none
