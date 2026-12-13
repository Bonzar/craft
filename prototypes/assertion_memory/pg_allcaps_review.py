"""Actual PG71 scoped owner edits and independent native lane admission; no model calls."""
import json
import os
from pathlib import Path
import sys
from uuid import uuid4

from psycopg.errors import InsufficientPrivilege

from .pg_launch_readiness import mounted_connections
from .pg_stock_intake_review import _sql
from .portable_runtime import Settings
from .queue_parallelism import DEFAULTS,MAX_SAFE_JSON_INTEGER,validate_limits


def prove():
    if sys.argv[1:]!=['--disconnected-allcaps-review']:
        raise SystemExit('protected disconnected all-lane fixture required')
    ready=Settings.load(os.environ,storage_preflight=True)
    if (ready.get('stage'),ready.get('migration_version'),ready.get('normal_product_admission'))!=('test',72,False):
        raise ValueError('sealed TEST PG71 profile required')
    p=mounted_connections('test')
    cfg=json.loads(Path(os.environ['ASSERTION_RUNTIME_CONFIG']).read_text())
    schema=cfg['storage']['postgres']['schema']
    counts=lambda:dict((lane,(cap,rows,held)) for lane,cap,rows,held in
                       _sql(p['diagnostic'],f'SELECT * FROM {schema}.read_current_lane_budget()',fetchall=True))
    owner=lambda:_sql(p['owner'],f'SELECT * FROM {schema}.read_private_owner_parallelism()')
    def setwide(vals,role='owner',rev=None):
        scope_rev=owner()[-1] if rev is None else rev
        return _sql(p[role],f'SELECT * FROM {schema}.set_private_owner_parallelism(%s::bigint,%s::bigint,%s::bigint,%s,%s)',
                    (*vals,scope_rev,uuid4().hex))
    scopes=('questions','utterances','links')
    exact=lambda numbers:tuple(validate_limits(dict(zip(scopes,numbers))).values())
    starts=counts()
    assert tuple(starts[k][0] for k in scopes)==tuple(DEFAULTS.values())==(50,50,50)
    for bad in (True,1.1,0,MAX_SAFE_JSON_INTEGER+1):
        try:exact((bad,1,1))
        except ValueError:pass
        else:raise AssertionError('typed limits admitted noncanonical value')
    assert setwide((MAX_SAFE_JSON_INTEGER+1,1,1)) is None
    try:setwide((71,71,71),role='capture')
    except InsufficientPrivilege:pass
    else:raise AssertionError('source worker unexpectedly holds owner role')
    def admission(name,n):
        group={'questions':('query','private_question_candidates'),
               'utterances':('capture','private_capture_candidates'),
               'links':('maintenance','private_refresh_candidates')}
        role,fn=group[name]
        return _sql(p[role],f'SELECT * FROM {schema}.{fn}(%s)',(n,),fetchall=True)
    selector=__import__('hashlib').sha256(b'pg71-ordinary-scoped-query-owner').hexdigest()
    query_ids=[]
    for i in range(62):
        message=json.dumps(dict(query=f'Isolated capacity question {i}',scope='pg69-owner',request_session_id='pg69-native-mixed'),
                           sort_keys=True,separators=(',',':'))
        row=_sql(p['query_issuer'],f'SELECT {schema}.admit_scoped_query(%s,%s,%s)',(selector,message,'pg71-query-'+str(i)))
        assert row[0] is not None
        query_ids.append(row[0])
    before=owner()[-1]
    large=exact((53,54,55))
    assert setwide(large)[:3]==large
    assert setwide((52,52,52),rev=before) is None
    big_rows={k:admission(k,65) for k in scopes}
    assert {k:len(v) for k,v in big_rows.items()}==dict(zip(scopes,large))
    source=[row[0] for row in big_rows['utterances'] if row[0] in {
           __import__('hashlib').sha256(f'pg71-source-{i}'.encode()).hexdigest() for i in range(62)}]
    queries=[item for (item,) in big_rows['questions'] if item in query_ids]
    links=[(key,gen) for key,gen in big_rows['links'] if key.startswith('pg71-link-')]
    assert min(len(source),len(queries),len(links))>1
    claimq=lambda key:_sql(p['query'],f'SELECT * FROM {schema}.claim_ready_resolved_capture_query(%s,120)',(key,))
    claims=lambda key:_sql(p['capture'],f'SELECT * FROM {schema}.claim_private_capture(%s,120)',(key,))
    claiml=lambda row:_sql(p['maintenance'],f'SELECT * FROM {schema}.claim_exact_maintenance(%s,%s,%s,120)',(*row,'0'*32))
    assert claimq(queries[0]) is not None
    afterq=counts();assert afterq['questions'][2]==starts['questions'][2]+1
    assert afterq['utterances'][2]==starts['utterances'][2] and afterq['links'][2]==starts['links'][2]
    assert claims(source[0]) is not None
    assert claiml(links[0]) is not None
    held=counts()
    assert [held[k][2]-starts[k][2] for k in scopes]==[1,1,1]
    assert setwide((1,54,55))[:3]==(1,54,55)
    assert claimq(queries[1]) is None
    assert len(admission('utterances',65))==54 and len(admission('links',65))==55
    assert claims(source[1]) is not None
    assert setwide((1,1,55))[:3]==(1,1,55)
    assert claims(source[2]) is None
    assert claiml(links[1]) is not None
    assert setwide((1,1,1))[:3]==(1,1,1)
    assert claiml(links[2]) is None
    squeezed=counts()
    assert [squeezed[k][2]-starts[k][2] for k in scopes]==[1,2,2]
    maximum=exact((MAX_SAFE_JSON_INTEGER,)*3)
    assert setwide(maximum)[:3]==maximum
    sparse=counts()
    assert all(sparse[k][1:]==squeezed[k][1:] for k in scopes)
    assert all(sparse[k][0]==MAX_SAFE_JSON_INTEGER for k in scopes)
    assert setwide((50,50,50))[:3]==(50,50,50)
    print(json.dumps(dict(stage='test',initial=[50,50,50],eligible_above_fifty=large,held_owned=[1,2,2],
                independent_selective_shrink=True,positive_exact_json_max=MAX_SAFE_JSON_INTEGER,
                maximum_lazy_no_slot_materialization=True,foreign_role_denied=True,model_calls=0)))


if __name__=='__main__':
    prove()
