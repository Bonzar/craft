"""Opt-in Base-owned short visible transcripts; never read native Codex logs."""
import argparse
from contextlib import closing, contextmanager
from functools import wraps
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import time
from uuid import uuid4

_LIMIT = 4096
_NAME = re.compile(r'[0-9a-f]{64}-[0-9a-f]{64}-[0-9a-f]{32}\.json')
_PENDING = re.compile(r'\.pending-[0-9a-f]{32}')
_TTL = 24*60*60
_SECRET = re.compile(r'(?i)-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)|https?://[^\s<>]+|(?:Bearer|Basic)\s+[^\s,;]+|'
                     r'(?:sk|ghp|gho|github_pat)[_-][A-Za-z0-9_-]{10,}|'
                     r'(?:api[_ -]?key|authorization|access[_ -]?token|refresh[_ -]?token|token|secret|password|cookie)["\']?\s*[:=]\s*'
                     r'(?:"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|[^\s,;}]+)|'
                     r'[A-Za-z0-9._~-]{48,}')
_MAX_ARTIFACTS = 64


def enabled():
    return os.environ.get('ASSERTION_APP_SERVER_VISIBLE_TRANSCRIPT') == '1'


def _utc():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


def _binding(database, db):
    from .database_clear import revision
    from .queue_rest import exact_database
    identity=exact_database(database)
    generation=hashlib.sha256(json.dumps([identity,revision(db)],separators=(',',':')).encode()).hexdigest()
    return {'database':str(database),'identity':list(identity),'generation':generation}


def _name(db, event):
    seen = db.execute('SELECT recorded_at FROM memory_raw_events WHERE id=?', (event,)).fetchone()
    if seen is None:
        return None
    return hashlib.sha256(json.dumps([event,seen[0]],separators=(',',':')).encode()).hexdigest()


@contextmanager
def _directory(database, *, create):
    p = database.with_name(database.name + '.app-server-transcripts')
    if create:
        p.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(p, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY | os.O_CLOEXEC)
    try:
        s = os.fstat(fd)
        if s.st_uid != os.geteuid() or stat.S_IMODE(s.st_mode) != 0o700:
            raise OSError('invalid transcript directory')
        yield fd
    finally:
        os.close(fd)


def _read(fd, name):
    with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                           dir_fd=fd), 'rb') as f:
        s = os.fstat(f.fileno())
        if not _private_file(s):
            raise OSError('invalid transcript receipt')
        blob = f.read(_LIMIT+1)
        if len(blob)>_LIMIT:
            raise ValueError('transcript receipt exceeds cap')
        return json.loads(blob)


@contextmanager
def _locked(fd):
    lock=os.open('.lock',os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW|os.O_NONBLOCK,0o600,dir_fd=fd)
    try:
        s=os.fstat(lock)
        if not _private_file(s):
            raise OSError('invalid lock')
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        yield
    finally:
        os.close(lock)


def _private_file(s):
    return (stat.S_ISREG(s.st_mode) and s.st_uid==os.geteuid()
            and s.st_nlink==1 and stat.S_IMODE(s.st_mode)==0o600)


def _publish(fd, name, value):
    data=json.dumps(value).encode()
    if len(data)>_LIMIT:
        raise ValueError('record exceeds cap')
    tmp='.pending-'+uuid4().hex
    with os.fdopen(os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,
                           0o600,dir_fd=fd),'wb') as f:
        try:
            f.write(data); f.flush(); os.fsync(f.fileno())
            os.rename(tmp,name,src_dir_fd=fd,dst_dir_fd=fd)
        finally:
            try: os.unlink(tmp,dir_fd=fd)
            except FileNotFoundError: pass


def _live_receipts(fd,generation,*,prune=False):
    out=[]
    now=time.time()
    for name in os.listdir(fd):
        if not (_NAME.fullmatch(name) or _PENDING.fullmatch(name)):
            continue
        s=os.stat(name,dir_fd=fd,follow_symlinks=False)
        if not _private_file(s):
            continue
        expired=not name.startswith(generation+'-') or now-s.st_mtime>=_TTL
        if expired and prune:
            # Caller holds the same lock used for pending creation/rename.
            os.unlink(name,dir_fd=fd)
        if not expired:
            out.append((s.st_mtime_ns,name))
    return [name for _,name in sorted(out)]


def _attest(fd,binding):
    # The running, opted-in Base writer attests its configured absolute DB.
    # This is a binding under existing OS authority, not a new access gate.
    previous=_read(fd,'binding.json')
    if not isinstance(previous,dict) or any(previous.get(k)!=binding[k] for k in ('database','identity')):
        raise ValueError('Base binding unavailable')
    return previous


def read(fd,binding,db,event,*,include_text):
    if _attest(fd,binding)!=binding:
        return []
    digest=_name(db,event)
    if digest is None:
        return []
    prefix=binding['generation']+'-'+digest+'-'
    names=[n for n in _live_receipts(fd,binding['generation']) if n.startswith(prefix)]
    records=[_read(fd,n) for n in names[-2:]]
    if not include_text:
        for record in records:
            for item in record.get('events',[]):
                item.pop('text',None)
    return records


def start(database, event):
    if not enabled() or not isinstance(event,str) or not event or len(event)>512:
        return None
    from .diagnostic_privacy import restricted
    if restricted():
        return None
    try:
        database=Path(database).resolve(strict=True)
        with closing(sqlite3.connect(database.as_uri()+'?mode=ro',uri=True,timeout=.3)) as db:
            db.execute('BEGIN')
            binding=_binding(database,db)
            digest=_name(db,event)
        if digest is not None:
            return Attempt(database,event,binding,digest)
    except (OSError, ValueError, sqlite3.Error):
        pass
    return None


class Attempt:
    def __init__(self,database,event,binding,digest):
        self.database,self.event,self.binding,self.digest=database,event,binding,digest
        self.include_text=os.environ.get('ASSERTION_APP_SERVER_TRANSCRIPT_TEXT')=='1'
        self.id=uuid4().hex
        self.started=time.monotonic()
        self.record={'attempt_id':self.id,'started_at':_utc(),'events':[],'truncated':False}

    def append(self,event,role,operation,**fields):
        if (role,operation)!=('cycle','lifecycle') and (
                role not in ('generator','reviewer') or operation not in ('construct','research','verify','repair',
                  'followup_draft','followup_verify')):
            return
        value=dict(kind=event,role=role,operation=operation,
                   at_ms=min(600000,round((time.monotonic()-self.started)*1000)),**fields)
        if event in ('turn_completed','turn_terminal_unobserved'):
            self.record['last_terminal']=value
            if value.get('status')=='failed' or event=='turn_terminal_unobserved':
                self.record.setdefault('first_failure', value)
        if event in ('cycle_failed','cycle_completed'):
            self.record['cycle_status']='failed' if event=='cycle_failed' else 'completed'
        queue=self.record['events']
        queue.append(value)
        if len(queue)>28 or len(json.dumps(self.record).encode())>_LIMIT-800:
            queue.pop()
            self.record['truncated']=True

    def save(self):
        from .diagnostic_privacy import restricted
        if restricted() or not self.record['events']:
            return
        try:
            self._save()
        except (OSError,ValueError,sqlite3.Error):
            # Diagnostics cannot change a model/publication outcome.
            pass

    def _save(self):
        with _directory(self.database,create=True) as fd, _locked(fd):
            with closing(sqlite3.connect(self.database.as_uri()+'?mode=ro',uri=True,timeout=.3)) as db:
                db.execute('BEGIN')
                if _binding(self.database,db)!=self.binding or _name(db,self.event)!=self.digest:
                    return
            _publish(fd,'binding.json',self.binding)
            generation=self.binding['generation']
            names=_live_receipts(fd,generation,prune=True)
            prefix=generation+'-'+self.digest+'-'
            old=[n for n in names if n.startswith(prefix)][:-1]
            old=set(old)|set(names[:max(0,len(names)-_MAX_ARTIFACTS+1)])
            _publish(fd,prefix+self.id+'.json',self.record)
            for name in old:
                os.unlink(name,dir_fd=fd)


def _visible_text(text):
    text=_SECRET.sub('[redacted]',text)
    return ''.join(ch if ch.isprintable() or ch in '\n\t' else ' ' for ch in text)


def observe_item(attempt, role, operation, item):
    if not isinstance(item,dict) or item.get('type')!='agentMessage' or item.get('phase') not in ('commentary','final_answer'):
        return
    text=item.get('text')
    if not isinstance(text,str):
        return
    # Whole overlong content is omitted, so cuts cannot expose a partial secret.
    if len(text)>1000:
        attempt.record['truncated']=True
        return
    if text:
        fields={'text':_visible_text(text)} if attempt.include_text else {}
        attempt.append('assistant',role,operation,phase=item['phase'],**fields)


def record_native_turn(method):
    """Observe the protocol on a single existing stdio turn without new RPCs."""
    @wraps(method)
    def recorded(self, request, *args, **kwargs):
        attempt=self.stats.get('visible_transcript')
        if attempt is None:
            return method(self,request,*args,**kwargs)
        wire=self.wire
        old_call,old_events=wire.call,wire.events
        role,operation=self.role,request.get('operation')
        accepted=None
        terminal=False
        seen=set()
        attempt.append('turn_requested',role,operation)

        def call(name,params):
            nonlocal accepted
            result=old_call(name,params)
            if name=='turn/start' and params.get('threadId')==self.thread:
                turn=result.get('turn',{}).get('id') if isinstance(result,dict) else None
                if isinstance(turn,str) and turn and turn not in self.stats['turn_ids'][self.thread]:
                    accepted=turn
                    attempt.append('turn_accepted',role,operation)
            return result

        def item(value):
            if not isinstance(value,dict):
                return
            ident=value.get('id')
            if isinstance(ident,str) and ident:
                if ident in seen:
                    return
                seen.add(ident)
            observe_item(attempt,role,operation,value)

        def events():
            nonlocal terminal
            from .turn_source.capture_repair import _provider_error_category
            for name,params in old_events():
                if accepted and isinstance(params,dict) and params.get('threadId')==self.thread:
                    if name=='item/completed' and params.get('turnId')==accepted:
                        item(params.get('item'))
                    elif name=='error' and params.get('turnId')==accepted:
                        retry=params.get('willRetry')
                        attempt.append('error',role,operation,
                                       category=_provider_error_category(params.get('error')),
                                       will_retry=retry if type(retry) is bool else None)
                    elif name=='turn/completed':
                        value=params.get('turn')
                        if isinstance(value,dict) and value.get('id')==accepted:
                            terminal=True
                            for child in value.get('items',[]) if isinstance(value.get('items'),list) else ():
                                item(child)
                            status=value.get('status')
                            attempt.append('turn_completed',role,operation,
                                status=status if status in ('failed','completed','interrupted') else 'unknown',
                                category=_provider_error_category(value.get('error')))
                yield name,params

        wire.call,wire.events=call,events
        try:
            return method(self,request,*args,**kwargs)
        finally:
            wire.call,wire.events=old_call,old_events
            if not terminal:
                attempt.append('turn_terminal_unobserved',role,operation)
    return recorded


def _read_job(database,job,replica,*,include_text=False,prune=False):
    with _directory(database,create=False) as fd:
        with closing(sqlite3.connect(database.as_uri()+'?mode=ro',uri=True,timeout=.3)) as db:
            db.execute('BEGIN')
            binding=_binding(database,db)
            _attest(fd,binding)
            if prune:
                with _locked(fd), closing(sqlite3.connect(
                        database.as_uri()+'?mode=ro',uri=True,timeout=.3)) as current:
                    latest=_binding(database,current)
                    _attest(fd,latest)
                    _live_receipts(fd,latest['generation'],prune=True)
                return {'pruned':True}
            identities=db.execute(
                'SELECT j.id,e.id,'+('e.prompt' if include_text else 'NULL')+',j.phase,j.status '
                'FROM memory_capture_jobs j JOIN memory_raw_events e ON e.id=j.event_id WHERE '+
                ('j.id=?' if job is not None else 'e.id=?')+
                ' ORDER BY j.id LIMIT 2', (job if job is not None else replica,)).fetchall()
            if len(identities)!=1:
                raise ValueError('exact source job required')
            job_id,event_id,body,phase,status=identities[0]
            text=_visible_text(body) if include_text else None
            attempts=read(fd,binding,db,event_id,include_text=include_text)
        with closing(sqlite3.connect(database.as_uri()+'?mode=ro',uri=True,timeout=.3)) as db:
            if _binding(database,db)!=binding:
                raise ValueError('database changed')
        return {'job_id':job_id,'replica_id':event_id,'phase':phase,'status':status,
                'source_text':text[:16000] if text is not None else None,
                'source_truncated':text is not None and len(text)>16000,
                'app_server_attempts':attempts,
                'transcript_scope':'Visible excerpts may contain sensitive data; redaction is best effort.'}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database',required=True,type=Path)
    parser.add_argument('--include-text',action='store_true',help='May reveal sensitive replica and model-visible text')
    choose=parser.add_mutually_exclusive_group(required=True)
    choose.add_argument('--job-id')
    choose.add_argument('--replica-id')
    choose.add_argument('--prune',action='store_true',help='Remove stale or expired private diagnostic receipts')
    a=parser.parse_args()
    try:
        if not a.database.is_absolute() or a.database.resolve(strict=True)!=a.database:
            raise ValueError('canonical database must be supplied')
        result=_read_job(a.database,a.job_id,a.replica_id,include_text=a.include_text,prune=a.prune)
    except (OSError,ValueError,sqlite3.Error):
        parser.exit(1,'Transcript unavailable for this exact job and Base-attested database.\n')
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=='__main__':
    main()
