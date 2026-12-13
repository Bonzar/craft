"""Read-only startup proof of the immutable private PG candidate, not admission."""
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat

from .pg_preflight_pins import PG47, REVISION_ROUTINES, ISSUER, WORKER
from .database_clear import INITIAL
from .db_adapters.postgres_schema_contract import GRANT_INTERFACE, RETIREMENT_INTERFACE


# Isolated receipt review pins, not normal operating profile admission.
WIDE_CHAIN=(
    (48,'48268b0e5b5478bfd1a7a1c8a911546231622fe2a9018ed4885604cb8e4cb957'),
    (49,'f73b753b16024ffa0f6defb945c9070848ca16acdf4ef4704dcf051daff09bac'),
)
LEGACY_CAPTURE_WIDTH=(
    'admit_private_capture(text,text,text,text,int,text,text,text,text,text)',
    'admit_private_capture_envelope(text,text,text,text,int,text,text,jsonb)',
    'admit_private_attributed_envelope(text,text,text,text,int,text,text,jsonb)',
    'admit_private_routable_attributed_envelope(text,text,text,text,int,text,text,jsonb)',
)
WIDE_CAPTURE=tuple(fn.replace(',int,',',bigint,',1) for fn in LEGACY_CAPTURE_WIDTH)
REPORT_EXISTING='report_existing_private_producer(text,text,text,bigint,bigint,text,bigint)'

SCOPED_UPDATE='dispatch_scoped_update(text,text,text,text,text,text,text,text,text,jsonb)'

WORKFLOW_NAME='verify_private_visual_workflow'
WORKFLOW=WORKFLOW_NAME+'(text[])'
ROLES={
    'capture':(WORKFLOW,'next_private_capture()','claim_private_capture(text,int)',
               'publish_private_capture_thought(text,text,text,text,text)'),
    'query':(WORKFLOW,'next_resolved_capture_query()','freeze_resolved_capture_query(text,text)'),
    'maintenance':(WORKFLOW,'next_private_refresh()','next_private_pair()',
                   'renew_private_pair(text,text,int)',
                   'publish_private_pair_merge_with_two_basis_dependents(text,text,text,text,text)'),
    'capture_issuer':('admit_private_capture(text,text,text,text,int,text,text,text,text,text)',),
    'query_issuer':('admit_scoped_query(text,text,text)','read_scoped_query(text,text)'),
    'visual':(),
}
LATEST_ROLES=ROLES | {
    'capture':ROLES['capture']+('private_capture_candidates(int)',),
    'query':ROLES['query']+('private_question_candidates(int)',),
    'maintenance':ROLES['maintenance']+('private_pair_candidates(int)','private_refresh_candidates(int)'),
    'visual':('read_private_queue_cards(text,text,text)','read_private_queue_card_control()'),
    'owner':('read_private_owner_pause()','set_private_owner_pause(boolean,text,text)',
             'read_private_owner_policy()','set_private_owner_policy(jsonb,text,text)',
             'read_private_owner_parallelism()','set_private_owner_parallelism(bigint,bigint,bigint,text,text)'),
    'diagnostic':('read_private_slot_diagnostics()','read_current_lane_budget()','verify_private_slot_diagnostic_stage(text[])'),
}
# Operations not shared with generic stage verification. Required as both
# positive and negative membership parts of the exact 44 binding.
REVIEW_ROLES={
    'capture':('private_capture_window_candidates(int)','claim_private_capture_group(text,int)',
               'renew_private_capture_group(text,text,text[],int)',
               'publish_private_capture_group(text,text,jsonb,int)'),
    'query':('claim_ready_resolved_capture_query(text,int)','begin_private_reviewed_query(text,text)',
             'finish_private_reviewed_query_limit(text,text,text)',
             'finish_private_reviewed_query_reuse(text,text,text,text,text,text,text)',
             'finish_private_reviewed_grounded_query(text,text,text,text,text,text,text)',
             'finish_private_reviewed_grounded_exact(text,text,text)'),
    'maintenance':('claim_private_pair(text,int)','freeze_pair_inputs(text,text)',
                   'claim_exact_maintenance(text,bigint,text,int)','freeze_two_basis_refresh(text,bigint,text)',
                   'publish_two_basis_refresh(text,bigint,text,text,text,text,text,text,text,boolean)'),
    'capture_issuer':('admit_private_capture_envelope(text,text,text,text,int,text,text,jsonb)',
                      'admit_private_routable_attributed_envelope(text,text,text,text,int,text,text,jsonb)',
                      'register_private_test_reset(text,text,text,text,text)','ack_private_test_reset(text,text,text,text)'),
    'owner':('read_private_test_clear_review()',),
}
MISSING=('portable_capture_registration_rearm_and_general_batches',
         'portable_general_query_outcomes_and_traces',
         'portable_general_maintenance_and_dependency_coalescing',
         'portable_queue_controls_and_owner_clear',
         'portable_visual_owner_and_transport',
         'exact_stage_live_model_release_acceptance')


def _package(*, historical, migration, attested_ledger=None):
    if historical or migration not in (47,72,73,74,75,76,77,78):
        raise ValueError('unsupported PostgreSQL launch migration pin')
    ledger=list(PG47)
    directory=Path(__file__).with_name('db_adapters')/'postgres_migrations'
    if attested_ledger is not None:
        if migration not in (75,76,77,78) or [version for version,_ in attested_ledger]!=list(range(1,migration+1)):
            raise ValueError('invalid attested PostgreSQL ledger')
        ledger=attested_ledger
    elif migration in (72,73,74,75):
        from .pg_sealed_profile import migration_pin
        ledger=migration_pin()
    for version,digest in ledger:
        files=list(directory.glob(f'{version:04d}_*.sql'))
        if len(files)!=1 or sha256(files[0].read_bytes()).hexdigest()!=digest:
            raise ValueError('PostgreSQL package migration digest differs')
    return ledger


def check_candidate(blueprint, connections, *, historical=False, scoped_update=False, attested_ledger=None):
    """Confirm actual ordinary logins and their guarded private capabilities."""
    target=blueprint.postgres
    sealed=target is not None and target.migration_version in (72,73,74,75,76,77,78)
    expanded=not historical and target is not None and target.migration_version in (44,45,46,47,49,72,73,74,75,76,77,78)
    exclusive_roles=REVIEW_ROLES
    if expanded and target.migration_version in (45,46,47,49,72,73,74,75,76,77,78):
        exclusive_roles=REVIEW_ROLES|{'query':REVIEW_ROLES['query']+REVISION_ROUTINES}
    if expanded and target.migration_version in (47,49,72,73,74,75,76,77,78):
        exclusive_roles=exclusive_roles|{'query':exclusive_roles['query']+WORKER,
                                        'query_issuer':exclusive_roles.get('query_issuer',())+ISSUER}
    wide=expanded and target.migration_version in (49,72,73,74,75,76,77,78)
    if wide:
        exclusive_roles=exclusive_roles|{'capture_issuer':WIDE_CAPTURE+(REPORT_EXISTING,)+tuple(
            fn for fn in REVIEW_ROLES['capture_issuer'] if fn not in LEGACY_CAPTURE_WIDTH)}
    obsolete=LEGACY_CAPTURE_WIDTH
    if sealed:
        obsolete=obsolete+(REPORT_EXISTING,)
        lifecycle=('register_existing_private_producer(text,text,text,text)',
                   'enroll_exact_private_producer(text,text,text)',
                   'report_private_producer_lifecycle(text,text,text,bigint,bigint,text,bigint,text)')
        exclusive_roles=exclusive_roles|{'capture_issuer':tuple(
             routine for routine in exclusive_roles['capture_issuer'] if routine!=REPORT_EXISTING)+lifecycle,
          'owner':exclusive_roles['owner']+('issue_private_producer_enrollment(text,text,text,text)',),
          'capture':exclusive_roles['capture']+('next_current_attributed_session(text,text)',
          'scoped_attributed_terminal_receipt(text,text,text)','read_current_source_scheduler()',
          'claim_current_group(text,int)','commit_current_prospective_group(text,text,jsonb,text,jsonb)',
          'claim_current_update(text,text)','refresh_current_update(text,text,text,text)',),
          'query':exclusive_roles['query']+('reuse_resolved_capture_answer(text,text,text,text,text,text)',)}
    if sealed:
        exclusive_roles=exclusive_roles|{'capture_issuer':exclusive_roles['capture_issuer']+
          ('admit_current_attributed_variable_held(text,text,text,text,bigint,text,text,jsonb)',)}
    if sealed and target.migration_version in (73,74,75,76,77,78):
        exclusive_roles=exclusive_roles|{
          'query':exclusive_roles['query']+('review_question_jobs(text,text)',),
          'maintenance':exclusive_roles['maintenance']+
            ('review_consolidation_jobs(text,text)','claim_current_consolidation(text)',
             'finish_current_consolidation(text,text,jsonb)')}
    base_roles=LATEST_ROLES
    if target is not None and not sealed:
        base_roles=LATEST_ROLES|{'diagnostic':tuple(r for r in LATEST_ROLES['diagnostic'] if r!='read_current_lane_budget()'),
                                'owner':tuple(r.replace('bigint,bigint,bigint','int,int,int') if r.startswith('set_private_owner_parallelism(') else r for r in LATEST_ROLES['owner'])}
    required=ROLES if historical else {kind:routines+(exclusive_roles.get(kind,()) if expanded else ())
                                      for kind,routines in base_roles.items()}
    if wide:
        required['capture_issuer']=tuple(fn for fn in required['capture_issuer'] if fn not in LEGACY_CAPTURE_WIDTH)
    if target is not None and target.migration_version in (77,78):
        native = ('claim_native_attributed_group(text,text,int)','finish_native_attributed_group(text,text,jsonb)')
        required['capture'] += native
        exclusive_roles['capture'] += native
    if target is not None and target.migration_version == 78:
        for role, routine in (('capture_issuer','admit_sites_single(text,text,text,text,jsonb)'),
                              ('query_issuer','read_sites_source(text[],text)')):
            required[role] += (routine,)
            exclusive_roles[role] = exclusive_roles.get(role,()) + (routine,)
    if scoped_update:
        if target is None or target.migration_version not in (75,76,77,78) or historical:
            raise ValueError('scoped UPDATE requires the exact TEST ledger')
        required['scoped_update']=(SCOPED_UPDATE,)
        exclusive_roles=exclusive_roles|{'scoped_update':(SCOPED_UPDATE,)}
    if target is None or blueprint.version!=2 or blueprint.backend!='postgresql' or set(connections)!=set(required):
        raise ValueError('exact stage PostgreSQL readiness binding required')
    stage=blueprint.stage
    if not historical and stage!='test':
        raise ValueError('PostgreSQL candidate is only packaged for TEST')
    schema=target.schema  # validated identifier by StorageBlueprint
    ledger=_package(historical=historical,migration=target.migration_version,attested_ledger=attested_ledger)
    if target.migration_version!=len(ledger):
        raise ValueError('PostgreSQL launch migration pin differs')
    roles=set()
    for kind,routines in required.items():
        try:
            with closing(connections[kind]()) as db,db.cursor() as c:
                c.execute('BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY')
                c.execute('SET LOCAL search_path=pg_catalog,pg_temp')
                c.execute("SET LOCAL statement_timeout='5s'")
                c.execute("""SELECT current_user,session_user,rolsuper,rolcreatedb,rolcreaterole,
                    rolreplication,rolbypassrls,has_schema_privilege(n.oid,'USAGE'),
                    has_schema_privilege(n.oid,'CREATE'),pg_has_role(n.nspowner,'MEMBER')
                    FROM pg_roles r CROSS JOIN pg_namespace n
                    WHERE r.rolname=current_user AND n.nspname=%s""",(schema,))
                identity=c.fetchone()
                if (not identity or identity[0]!=identity[1] or identity[0] in roles
                        or not identity[0].endswith('_'+stage)
                        or identity[2:]!=(False,False,False,False,False,True,False,False)):
                    raise ValueError('ordinary stage login required')
                roles.add(identity[0])
                c.execute("""SELECT EXISTS(SELECT 1 FROM pg_class t JOIN pg_namespace n
                   ON t.relnamespace=n.oid WHERE n.nspname=%s AND t.relkind IN ('r','p','v','m','f')
                   AND (has_table_privilege(t.oid,'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
                    OR has_any_column_privilege(t.oid,'INSERT,UPDATE,REFERENCES')))""",(schema,))
                if c.fetchone()!=(False,):
                    raise ValueError('direct table mutation grants are forbidden')
                if kind=='scoped_update':
                    c.execute('''SELECT count(*) FROM pg_class t JOIN pg_namespace n ON n.oid=t.relnamespace
                        WHERE n.nspname=%s AND t.relkind IN ('r','p','v','m','f')
                        AND (has_table_privilege(t.oid,'SELECT') OR has_any_column_privilege(t.oid,'SELECT'))''',(schema,))
                    if c.fetchone()!=(0,):
                        raise ValueError('scoped UPDATE table reads are forbidden')
                    c.execute('''SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
                        WHERE n.nspname=%s AND has_function_privilege(p.oid,'EXECUTE')''',(schema,))
                    if c.fetchone()!=(1,):
                        raise ValueError('scoped UPDATE requires exactly one callable routine')
                for routine in routines:
                    c.execute("SELECT has_function_privilege(to_regprocedure(%s),'EXECUTE')",
                              (schema+'.'+routine,))
                    if c.fetchone()!=(True,):
                        raise ValueError('guarded runtime operation is missing: '+routine)
                if wide:
                    for routine in obsolete:
                        c.execute("SELECT has_function_privilege(to_regprocedure(%s),'EXECUTE')",
                                  (schema+'.'+routine,))
                        if c.fetchone()!=(False,):
                            raise ValueError('legacy-width write or obsolete report is forbidden: '+routine)
                if not historical:
                    for other in ('owner','diagnostic','visual'):
                        if other==kind:
                            continue
                        for routine in required[other]:
                            c.execute("SELECT has_function_privilege(to_regprocedure(%s),'EXECUTE')",
                                      (schema+'.'+routine,))
                            if c.fetchone()!=(False,):
                                raise ValueError('cross-role guarded operation is forbidden')
                if expanded:
                    for other, exclusive in exclusive_roles.items():
                        if other==kind or other in ('owner','diagnostic','visual'):
                            continue
                        for routine in exclusive:
                            c.execute("SELECT has_function_privilege(to_regprocedure(%s),'EXECUTE')",
                                      (schema+'.'+routine,))
                            if c.fetchone()!=(False,):
                                raise ValueError('cross-role reviewed write or lease is forbidden')
                if kind=='diagnostic':
                    c.execute(f'SELECT {schema}.verify_private_slot_diagnostic_stage(%s::text[])',
                              ([digest for _,digest in ledger],))
                    if c.fetchone()!=(True,):
                        raise ValueError('diagnostic stage ledger or capacity differs')
                if kind in ('capture','query','maintenance'):
                    c.execute(f'SELECT {schema}.{WORKFLOW_NAME}(%s::text[])',([digest for _,digest in ledger],))
                    if c.fetchone()!=(True,):
                        raise ValueError('worker stage ledger or generation differs')
                if kind=='visual':
                    if wide:
                        from .db_adapters.postgres_schema_contract import verify_wide_ingest_review
                        verify_wide_ingest_review(c,schema)
                    c.execute(f'SELECT version,digest FROM {schema}.memory_base_pg_migrations ORDER BY version')
                    if c.fetchall()!=ledger:
                        raise ValueError('exact ordered ledger differs')
                    c.execute(f'SELECT schema_version,adapter_version,stage,grant_interface,retirement_interface '
                              f'FROM {schema}.memory_base_pg_contract')
                    if c.fetchall()!=[(target.schema_version,target.adapter_version,stage,GRANT_INTERFACE,RETIREMENT_INTERFACE)]:
                        raise ValueError('visual stage authority differs')
                    c.execute(f'SELECT s.revision,g.generation FROM {schema}.memory_database_clear_state s '
                              f'LEFT JOIN {schema}.memory_database_clear_cutover g USING(singleton)')
                    if c.fetchall()!=[(INITIAL,None)]:
                        raise ValueError('visual generation differs')
                c.execute('ROLLBACK')
        except (KeyboardInterrupt,SystemExit):
            raise
        except Exception as e:
            message=str(e) if type(e) is ValueError and str(e).startswith(('guarded runtime operation is missing: ','cross-role ','legacy-width ','direct table ','ordinary stage ','exact ordered ','visual generation ','visual stage ','diagnostic stage ','worker stage ')) else ''
            raise ValueError('PostgreSQL candidate readiness denied: '+kind+(' ('+message+')' if message else '')) from None
    return {'stage':stage,'migration_version':len(ledger),'generation':'initial',
            'verified_roles':sorted(required),'candidate_ready':True,
            **({'reviewed_ingest_sequence_max':9007199254740991} if wide else {}),
            'portable_runtime_ready':False,'missing_product_routes':(
                MISSING if not expanded else ('portable_single_generation_composition',
                    'portable_general_answer_update_and_followup','portable_confirmed_clear_and_producer_lifecycle',
                    'portable_general_query_bounds_and_temporal_controls',
                    'exact_stage_live_model_release_acceptance'))}


def mounted_connections(stage, *, mount=Path('/run/secrets/base-postgres.json'), unix_only=False, expected_digest=None, scoped_update=False, provisioned_test=False):
    """Separate read-only secret mount from the non-secret stage settings."""
    def distinct(pairs):
        fields=dict(pairs)
        if len(fields)!=len(pairs):
            raise ValueError('duplicate secret binding')
        return fields
    try:
        if stage not in ('test','prod') or any(key.startswith('PG') for key in os.environ):
            raise ValueError('ambient PostgreSQL settings are forbidden')
        with os.fdopen(os.open(mount,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC),'rb') as f:
            info=os.fstat(f.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid not in (0,os.geteuid())
                    or info.st_mode&0o077 or info.st_nlink!=1):
                raise ValueError('unprotected binding')
            raw=f.read(16385)
        if len(raw)>16384:
            raise ValueError('oversize binding')
        if expected_digest is not None and sha256(raw).hexdigest()!=expected_digest:
            raise ValueError('signed PostgreSQL mount identity differs')
        if scoped_update and (stage!='test' or not unix_only or expected_digest is None):
            raise ValueError('scoped UPDATE requires a signed isolated TEST mount')
        roles=set(LATEST_ROLES)|({'scoped_update'} if scoped_update else set())
        secret=json.loads(raw,object_pairs_hook=distinct)
        if (type(secret) is not dict or set(secret)!={'stage','connections'} or secret['stage']!=stage
                or type(secret['connections']) is not dict or set(secret['connections'])!=roles
                or any(type(dsn) is not str or not dsn for dsn in secret['connections'].values())):
            raise ValueError('incorrect binding')
        from psycopg import connect
        from psycopg.conninfo import conninfo_to_dict
        parsed={kind:conninfo_to_dict(dsn) for kind,dsn in secret['connections'].items()}
        allowed={'host','port','dbname','user','password','sslmode','sslrootcert'}
        for info in parsed.values():
            if (not {'host','port','dbname','user'}<=info.keys()<=allowed
                    or any(not info[k] for k in ('host','port','dbname','user'))
                    or ',' in info['host'] or not info['port'].isascii() or not info['port'].isdigit()
                    or not 1<=int(info['port'])<=65535
                    or (not info['host'].startswith('/') and (unix_only or info.get('sslmode')!='verify-full'))):
                raise ValueError('expected one explicit protected database endpoint')
        if provisioned_test:
            from .pg75_test_init import BINDINGS, ROLES, role_document
            if stage!='test' or not scoped_update or raw!=role_document():
                raise ValueError('invalid initialized TEST role document')
            password_file = BINDINGS/'role-passwords.json'
            with os.fdopen(os.open(password_file,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK),'rb') as stream:
                info = os.fstat(stream.fileno())
                if (info.st_uid!=os.geteuid() or not stat.S_ISREG(info.st_mode)
                        or info.st_nlink!=1 or stat.S_IMODE(info.st_mode)!=0o600):
                    raise ValueError('unsafe initialized TEST role credentials')
                passwords = json.loads(stream.read(16384),object_pairs_hook=distinct)
            if set(passwords)!=set(ROLES.values()) or any(not re.fullmatch('[a-f0-9]{64}',value)
                                                         for value in passwords.values()):
                raise ValueError('invalid initialized TEST role credentials')
            for info in parsed.values():
                info['password'] = passwords[info['user']]
        if len({(info['host'],info['port'],info['dbname']) for info in parsed.values()})!=1:
            raise ValueError('stage roles require one database endpoint')
    except Exception:
        raise ValueError('protected PostgreSQL stage connection binding unavailable') from None
    return {kind:lambda info=info:connect(**info,autocommit=True,connect_timeout=5,options='')
            for kind,info in parsed.items()}
