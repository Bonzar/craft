"""Single declarative storage admission for all roles of the portable Base."""
from dataclasses import dataclass
from pathlib import Path
import re

from .db_adapters.postgres_schema_contract import ADAPTER_VERSION, SCHEMA_VERSION


ROLES=('api','workers','queue_read','visual')
_PG_GAPS=('schema_and_authoritative_grants','native_api_store','native_worker_store',
          'native_queue_read','native_visual_read')
PG_CANDIDATE_MIGRATION=45
PG_PREFLIGHT_MIGRATIONS=frozenset((32,44,PG_CANDIDATE_MIGRATION,46,47,49,72,73,74,75,76,77,78))


@dataclass(frozen=True)
class PostgresTarget:
    schema: str
    schema_version: int
    adapter_version: str
    migration_version: int | None = None


@dataclass(frozen=True)
class StorageBlueprint:
    version: int
    backend: str
    stage: str
    sqlite_path: Path | None
    postgres: PostgresTarget | None

    def plan(self):
        """Non-secret plan metadata. This cannot supply runtime capabilities."""
        roles={role:self.backend for role in ROLES}
        return {'version':self.version,'backend':self.backend,'stage':self.stage,
                'roles':roles,
                'expected_postgres':None if self.postgres is None else {
                    'schema':self.postgres.schema,'schema_version':self.postgres.schema_version,
                    'adapter_version':self.postgres.adapter_version,
                    **({} if self.postgres.migration_version is None else
                       {'migration_version':self.postgres.migration_version})},
                'missing':() if self.backend=='sqlite' else (
                    (() if self.postgres is not None else ('configured_postgres_target',)) + _PG_GAPS)}

    def verify_postgres_queue_read(self, *, connect, release_identity, model_configured, interactive_enabled):
        """Trusted deployment preflight only; incapable of activating runtime."""
        if self.backend!='postgresql' or self.postgres is None:
            raise ValueError('explicit PostgreSQL target required before queue preflight')
        from .db_adapters.postgres_queue_read import PostgresQueueRead
        reader=PostgresQueueRead(connect,self.postgres.schema,self.stage,release_identity,
                                 model_configured,interactive_enabled)
        reader.snapshot(limit=1,offset=0)
        return reader

    def admit(self):
        if self.backend!='sqlite' or self.sqlite_path is None:
            missing=', '.join(self.plan()['missing'])
            raise ValueError('PostgreSQL is not supported by the portable Base runtime yet: '+missing)
        return self

    def bind_private_sqlite_path(self,path):
        """Existing root-owned private SQLite binding, never a backend override."""
        self.admit()
        return StorageBlueprint(self.version,self.backend,self.stage,path,None)

    def database_for(self,role):
        if role not in ROLES:
            raise ValueError('unknown Base storage role')
        return self.admit().sqlite_path


def storage_blueprint(state: Path, configured: object, *, stage: str) -> StorageBlueprint:
    common={'version','backend'}
    invalid='invalid Base storage configuration'
    if (stage not in ('test','prod') or type(configured) is not dict or not common<=configured.keys()
            or type(configured['version']) is not int or configured['version'] not in (1,2)):
        raise ValueError(invalid)
    backend=configured['backend']
    version=configured['version']
    if backend=='sqlite' and version==1 and configured.keys()==common:
        return StorageBlueprint(1,'sqlite',stage,state/'memory.sqlite3',None)
    if backend!='postgresql':
        raise ValueError(invalid)
    if version==1 and configured.keys()==common:
        return StorageBlueprint(1,'postgresql',stage,None,None)
    if configured.keys()!=common|{'postgres'}:
        raise ValueError(invalid)
    target=configured['postgres']
    target_keys={'schema','schema_version','adapter_version'}
    if version==2:
        target_keys|={'stage','migration_version'}
    if (type(target) is not dict or target.keys()!=target_keys
            or type(target['schema_version']) is not int or target['schema_version']!=SCHEMA_VERSION
            or target['adapter_version']!=ADAPTER_VERSION
            or not isinstance(target['schema'],str) or not re.fullmatch(r'[a-z_][a-z_0-9]{0,62}',target['schema'])
            or target['schema'].startswith('pg_') or target['schema']=='information_schema'):
        raise ValueError(invalid)
    if version==2 and (target['stage']!=stage or not target['schema'].endswith('_'+stage)
                       or type(target['migration_version']) is not int
                       or target['migration_version'] not in PG_PREFLIGHT_MIGRATIONS
                       or (target['migration_version']>=44 and stage!='test')):
        raise ValueError(invalid)
    return StorageBlueprint(version,'postgresql',stage,None,PostgresTarget(
        target['schema'],target['schema_version'],target['adapter_version'],target.get('migration_version')))


def runtime_database_path(state: Path, configured: object) -> Path:
    """Compatibility helper for the existing SQLite-only callers."""
    return storage_blueprint(state,configured,stage='test').database_for('api')
