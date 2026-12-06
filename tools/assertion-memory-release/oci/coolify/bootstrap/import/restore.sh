#!/bin/sh
set -eu
umask 077
fail() { echo "Coolify import refused or failed; inspect the isolated bundle and target" >&2; exit 1; }
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
export PGHOST=postgres PGDATABASE=coolify PGUSER=coolify PGCONNECT_TIMEOUT=8
export PGPASSWORD="$(cat /stage/ready/postgres-password)"
digest=$(cat /stage/ready/digest)
# pg_restore renders the full trusted archive; psql runs it in the same
# transaction and connection as the lock, preconditions and receipt.
pg_restore --no-acl --no-owner --exit-on-error --file="$work/archive.sql" /stage/ready/instance.dmp > /dev/null 2>&1 || fail
(
cd "$work"
psql -X --quiet --set=ON_ERROR_STOP=on --set="digest=$digest" <<'SQL'
BEGIN;
SELECT pg_advisory_xact_lock(941786, 4710);
SELECT to_regclass('craft_coolify_import.receipt') IS NOT NULL AS has_receipt \gset
\if :has_receipt
    SELECT count(*)=1 AND coalesce(bool_and(digest=:'digest'),false) AS same_bundle FROM craft_coolify_import.receipt \gset
    \if :same_bundle
    \else
        SELECT 1/0;
    \endif
\else
    DO $$
    BEGIN
        IF
            EXISTS (SELECT FROM pg_namespace WHERE nspname NOT IN ('public','information_schema','pg_catalog','pg_toast'))
            OR EXISTS (SELECT FROM pg_class WHERE relnamespace = 'public'::regnamespace)
            OR EXISTS (SELECT FROM pg_proc WHERE pronamespace = 'public'::regnamespace)
            OR EXISTS (SELECT FROM pg_type WHERE typnamespace = 'public'::regnamespace)
            OR EXISTS (SELECT FROM pg_extension WHERE extname <> 'plpgsql')
            OR EXISTS (SELECT FROM pg_event_trigger)
            OR EXISTS (SELECT FROM pg_foreign_data_wrapper)
            OR EXISTS (SELECT FROM pg_publication)
            OR EXISTS (SELECT FROM pg_subscription WHERE subdbid = (SELECT oid FROM pg_database WHERE datname=current_database()))
            OR EXISTS (SELECT FROM pg_default_acl)
        THEN RAISE EXCEPTION 'target is not empty'; END IF;
    END $$;
    \i archive.sql
    SELECT 1 / ((
        to_regclass('public.instance_settings') IS NOT NULL
        AND to_regclass('public.personal_access_tokens') IS NOT NULL
        AND to_regclass('public.migrations') IS NOT NULL
    )::int);
    CREATE SCHEMA craft_coolify_import;
    CREATE TABLE craft_coolify_import.receipt (digest text PRIMARY KEY);
    INSERT INTO craft_coolify_import.receipt VALUES (:'digest');
\endif
COMMIT;
SQL
) >/dev/null 2>&1 || fail
echo "Coolify import: verified"
