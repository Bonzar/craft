"""Observe only disposable eval DB state; never alter scheduling or job records."""
import collections
import datetime as dt
import json
import time

PHASES={'extract','excluded','audit','link','refresh','done','complete','consolidate','build','derive','verify'}
STATES={'pending','waiting_model','waiting_origin','running','completed','failed','cancelled'}
ERROR_TYPES={'ModelError','ModelProviderUnavailable','RuntimeError','ValueError','ThoughtConflict','OperationalError','TimeoutError'}
KINDS={
    'timeout':('timed out','timeout'),
    'model_cli_unavailable':('model command could not','provider unavailable'),
    'model_response_incomplete':('invalid event stream','completed model response'),
    'claim_exhausted':('lease expired too many times',),
    'context_capacity':('context capacity',),
    'sqlite_busy':('database is locked','database is busy'),
}
def error_kind(raw):
    if not raw:return None
    family=raw.split(':',1)[0]
    family=family if family in ERROR_TYPES else 'other'
    lower=raw.casefold()
    return [family,next((k for k,terms in KINDS.items() if any(t in lower for t in terms)),'unclassified')]

def safe(field,known):return field if field in known else 'other'
def instant(s):return dt.datetime.fromisoformat(s.replace('Z','+00:00')).timestamp()

def disposition(row, now):
    s=row['status']
    if s=='completed':return 'terminal'
    if s in ('failed','cancelled'):return 'failed'
    if s=='waiting_origin':return 'blocked'
    if s=='waiting_model':return 'eligible' if row['lane']=='raw' else 'blocked'
    if s not in ('running','pending'):return 'blocked'
    stamp=row['lease_until'] if s=='running' else row['available_at']
    if not stamp:return 'blocked'
    return 'backoff' if instant(stamp)>now else 'eligible'

def emit(stage,rows,now,turn):
    summary=collections.Counter()
    raw=[]
    for r in rows:
        state=safe(r['status'],STATES); phase=safe(r['phase'],PHASES); kind=error_kind(r['error'])
        due=disposition(r,now)
        summary[(r['lane'],phase,state,due,r['attempts'],tuple(kind or []))]+=1
        if r['lane']=='raw':
            raw.append(dict(position=r['position'],phase=phase,status=state,disposition=due,attempts=r['attempts'],error=kind))
    print(json.dumps(dict(stage=stage,turn=turn,raw=raw,counts=[
        dict(lane=a,phase=b,task_state=c,disposition=d,attempts=e,error=f or None,count=n)
        for (a,b,c,d,e,f),n in sorted(summary.items())])),flush=True)

def settle(read, run_eligible, observe, *, now=time.time, sleep=time.sleep, attempts_limit):
    """Use actual persisted due times and the installed queue retry limit."""
    reads={}
    while True:
        rows=read(); t=now()
        pending=[r for r in rows if disposition(r,t)!='terminal']
        if not pending:return
        classes=[disposition(r,t) for r in pending]
        if 'failed' in classes:observe('failed',rows,t);raise AssertionError('ordinary worker terminal failure')
        if 'blocked' in classes:observe('blocked',rows,t);raise AssertionError('ordinary worker blocked by input or work state')
        due=[r for r in pending if disposition(r,t)=='eligible']
        if not due:
            resume=min(instant(r['lease_until'] if r['status']=='running' else r['available_at']) for r in pending)
            observe('backoff',rows,t);sleep(max(0,resume-t));continue
        # A worker returning without making a persisted transition is not a
        # backoff and must not be retried against the same due work indefinitely.
        signature=tuple((r['lane'],r['identity'],r['phase'],r['status'],r['attempts'],
                         r['available_at'],r['lease_until'],r['error']) for r in due)
        logical=tuple((r['lane'],r['identity'],r['phase'],r['status'],r['attempts']) for r in due)
        reads[logical]=reads.get(logical,0)+1
        if reads[logical]>attempts_limit:
            observe('retry_exhausted',rows,t);raise AssertionError('ordinary worker did not progress within installed retry policy')
        observe('worker_enter',rows,t)
        try:run_eligible()
        except Exception as error:
            observe('worker_raised_'+safe(type(error).__name__,ERROR_TYPES),read(),now())
            raise AssertionError('ordinary worker raised before settling') from None
        new=read();at=now()
        observe('worker_return',new,at)
        after=tuple((r['lane'],r['identity'],r['phase'],r['status'],r['attempts'],
                     r['available_at'],r['lease_until'],r['error']) for r in new if disposition(r,at)=='eligible')
        if signature==after:
            observe('no_due_progress',new,at);raise AssertionError('ordinary worker returned without advancing due work')
