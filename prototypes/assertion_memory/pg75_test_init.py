"""One-shot clean TEST provisioning. No production or SQLite input."""
from hashlib import sha256
import fcntl
import json
import os
from pathlib import Path
import re
from secrets import token_hex
import stat

from .pg_launch_readiness import LATEST_ROLES

DATABASE = 'assertion_pg75_test'
SOCKET = '/run/craft-base-postgres'
BINDINGS = Path('/run/craft-pg75-test')
SCHEMA = 'pg72_data_test'
PACKAGE = Path(__file__).resolve().parents[2]
FIXTURES = PACKAGE/'tools/assertion-memory-qa/fixtures/pg75'
ROLES = {key:f'pg72_{key}_test' for key in sorted(LATEST_ROLES)}
ROLES['scoped_update'] = 'pg74_scoped_worker_fixture_test'


def role_document():
    return (json.dumps({'stage':'test','connections':{
        kind:f'host={SOCKET} port=5432 dbname={DATABASE} user={role}'
        for kind, role in ROLES.items()}}, sort_keys=True, separators=(',',':'))+'\n').encode()


def publish(path, value, *, uid):
    if path.exists():
        current = path.lstat()
        if (not stat.S_ISREG(current.st_mode) or current.st_uid != uid or current.st_nlink != 1
                or stat.S_IMODE(current.st_mode) != 0o600 or path.read_bytes() != value):
            raise ValueError('existing TEST bootstrap file changed')
        return
    scratch = path.parent/('.'+path.name+'.tmp')
    fd = os.open(scratch,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,'wb') as stream:
        stream.write(value)
        stream.flush()
        os.fchown(stream.fileno(),uid,uid)
        os.fsync(stream.fileno())
    os.replace(scratch,path)
    fd = os.open(path.parent,os.O_DIRECTORY|os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def migration_rows():
    paths = sorted((PACKAGE/'prototypes/assertion_memory/db_adapters/postgres_migrations').glob('*.sql'))
    rows = [(int(path.name[:4]),sha256(path.read_bytes()).hexdigest(),path) for path in paths]
    if [row[0] for row in rows]!=list(range(1,78)):
        raise ValueError('expected clean TEST ledger 1 through 77')
    return rows


def verify_settings(path, expected):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
        meta = os.fstat(stream.fileno())
        if (not stat.S_ISREG(meta.st_mode) or meta.st_uid not in (0, 10000)
                or meta.st_nlink != 1 or meta.st_mode & 0o077):
            raise ValueError('expected protected TEST PostgreSQL settings file')
        raw = stream.read(65537)
    if (len(raw) > 65536 or not re.fullmatch(r'[a-f0-9]{64}', expected)
            or sha256(raw).hexdigest() != expected):
        raise ValueError('protected TEST PostgreSQL settings differ from the signed release')
    profile = json.loads(raw)
    if (profile.get('stage') != 'test' or profile.get('pg_release_attestation') is not True
            or profile.get('pg_isolated_scope', {}).get('mode') != 'scoped_update'
            or profile.get('storage', {}).get('backend') != 'postgresql'
            or profile.get('storage', {}).get('postgres', {}).get('migration_version') != 77):
        raise ValueError('expected signed TEST PostgreSQL 77 settings')


def provision():
    import psycopg
    from psycopg import sql

    verify_settings('/run/craft-base-settings.json', os.environ.get('CRAFT_TEST_CONFIG_SHA256', ''))
    os.umask(0o077)
    info = BINDINGS.stat()
    if (os.geteuid()!=0 or BINDINGS.resolve()!=BINDINGS or info.st_uid!=0 or info.st_mode&0o022):
        raise ValueError('expected dedicated TEST provisioning volume')
    with (BINDINGS/'init.lock').open('a+b') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        with psycopg.connect(host=SOCKET,port=5432,dbname='postgres',user='postgres',autocommit=True,
                             connect_timeout=5) as admin:
            if admin.execute("""SELECT current_user,inet_server_addr() IS NULL,
                        current_setting('listen_addresses'),current_setting('server_version_num')""").fetchone()!=(
                            'postgres',True,'','170012'):
                raise ValueError('expected pinned private TEST PostgreSQL')
            wrong = admin.execute('SELECT datname FROM pg_database WHERE NOT datistemplate AND datname NOT IN (%s,%s)',
                                  ('postgres',DATABASE)).fetchone()
            if wrong:
                raise ValueError('TEST cluster is not dedicated')
            if not admin.execute('SELECT 1 FROM pg_database WHERE datname=%s',(DATABASE,)).fetchone():
                admin.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(DATABASE)))

        with psycopg.connect(host=SOCKET,port=5432,dbname=DATABASE,user='postgres',connect_timeout=5) as db:
            rows = migration_rows()
            ledger = [(i,digest) for i,digest,_ in rows]
            existing = db.execute("SELECT to_regclass('pg72_data_test.memory_base_pg_migrations')").fetchone()[0]
            password_path = BINDINGS/'role-passwords.json'
            if existing and not password_path.exists():
                raise ValueError('existing TEST DB missing its credential binding')
            if not password_path.exists():
                publish(password_path,(json.dumps({role:token_hex(32) for role in ROLES.values()},sort_keys=True)+'\n').encode(),uid=10000)
            password_bytes = password_path.read_bytes()
            publish(password_path,password_bytes,uid=10000)
            passwords = json.loads(password_bytes)
            if (set(passwords)!=set(ROLES.values())
                    or any(not re.fullmatch('[a-f0-9]{64}',value) for value in passwords.values())):
                raise ValueError('invalid TEST credential binding')
            if existing:
                if db.execute('SELECT version,digest FROM pg72_data_test.memory_base_pg_migrations ORDER BY version').fetchall()!=ledger:
                    raise ValueError('existing TEST ledger differs')
            else:
                db.execute((FIXTURES/'roles.sql').read_text())
                db.execute((FIXTURES/'schema.sql').read_text().removeprefix('BEGIN;\n').replace('assertion_pg75_sol_fixture',DATABASE))
                for version,digest,path in rows:
                    migration = path.read_text().replace('@schema@',SCHEMA).replace('@stage@','test').replace('@issuer@',ROLES['capture_issuer'])
                    db.execute(migration)
                    db.execute('INSERT INTO pg72_data_test.memory_base_pg_migrations VALUES (%s,%s)', (version,digest))
                db.execute((FIXTURES/'schema-grants.sql').read_text().removesuffix('COMMIT;\n'))
                review = (FIXTURES/'review-grants.sql').read_text().split('INSERT INTO pg72_data_test.memory_ingest_streams',1)[0]
                db.execute(review.removeprefix('BEGIN; SET LOCAL ROLE pg72_setup_test;\n'))
                db.execute((FIXTURES/'worker-grants.sql').read_text())
                db.execute((FIXTURES/'native-group-grants.sql').read_text())
                db.execute('RESET ROLE')
                db.execute('CREATE ROLE pg74_scoped_worker_fixture_test LOGIN NOINHERIT')
                db.execute('GRANT USAGE ON SCHEMA pg72_data_test TO pg74_scoped_worker_fixture_test')
                db.execute('GRANT EXECUTE ON FUNCTION pg72_data_test.dispatch_scoped_update(text,text,text,text,text,text,text,text,text,jsonb) TO pg74_scoped_worker_fixture_test')
                for role,password in passwords.items():
                    db.execute(sql.SQL('ALTER ROLE {} PASSWORD {}').format(sql.Identifier(role),sql.Literal(password)))
        publish(BINDINGS/'base-postgres.json',role_document(),uid=10000)


if __name__=='__main__':
    try:
        provision()
    except Exception:
        raise SystemExit('Clean Base TEST PostgreSQL initialization failed') from None
    print('Clean Base TEST PostgreSQL initialized')
