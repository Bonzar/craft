"""Checkpoint guards for a private, stopped, disposable Kompus eval."""
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat

SCOPE='kompus-sequential'
OWNER='synthetic-eval-user'

def guard(ok,error):
    if not ok:raise AssertionError(error)

def source_fingerprint(position,text):
    fields=[SCOPE,f'{SCOPE}-{position:02}',OWNER,text,
            f'urn:assertion-memory-eval:{SCOPE}:{position}',SCOPE,'user',position]
    return 'sha256:'+hashlib.sha256(json.dumps(fields,ensure_ascii=False).encode()).hexdigest()

def inspect(db,turns):
    # Receipt+event+position must agree; neither a matching count nor an
    # event ID is sufficient to skip a submitted input.
    rows=db.execute("""SELECT m.message_id,m.payload,m.event_id,p.position,r.prompt,r.actor,r.source,r.scope,j.status
        FROM memory_message_receipts m LEFT JOIN memory_raw_events r ON r.id=m.event_id
        LEFT JOIN memory_event_positions p ON p.event_id=m.event_id
        LEFT JOIN memory_capture_jobs j ON j.id=m.event_id AND j.event_id=m.event_id
        WHERE m.session_id=? ORDER BY p.position""",(SCOPE,)).fetchall()
    guard(0<len(rows)<=len(turns),'resume requires an exact nonempty submitted prefix')
    guard(db.execute('SELECT count(*) FROM memory_raw_events').fetchone()[0]==len(rows),
          'disposable database contains foreign records')
    guard(db.execute('SELECT count(*) FROM memory_message_receipts').fetchone()[0]==len(rows),
          'disposable database contains foreign receipts')
    guard(len({r[2] for r in rows})==len(rows),'duplicate event identity in checkpoint')
    for n,(mid,receipt,event,pos,prompt,actor,source,scope,job) in enumerate(rows):
        guard(mid==f'{SCOPE}-{n:02}' and receipt==source_fingerprint(n,turns[n]) and event
              and pos==n and prompt==turns[n] and actor==OWNER and scope==SCOPE
              and source==f'urn:assertion-memory-eval:{SCOPE}:{n}' and job=='completed',
              'submitted prefix differs or raw source is not yet complete')
    inwork=db.execute("""SELECT thought_id,action,status,attempts,lease_token,lease_until,available_at,
          desired_generation,completed_generation FROM memory_thought_work
          WHERE status!='completed' ORDER BY thought_id""").fetchall()
    guard(len(inwork)==1 and inwork[0][1:3]==('consolidate','running'),
          'resume requires exactly one interrupted consolidation, no other unfinished work')
    guard(db.execute("SELECT count(*) FROM memory_capture_jobs WHERE status!='completed'").fetchone()[0]==0,
          'additional unfinished raw work prohibits recovery')
    identity,action,status,attempts,token,lease,available,desired,completed=inwork[0]
    guard(bool(identity and token and lease) and type(attempts) is int and attempts>0,
          'running job lacks a verifiable lease and attempt')
    pins=dict(prefix=len(rows),sources=[list(r[:4]) for r in rows],interrupted=list(inwork[0]))
    stamp=hashlib.sha256(json.dumps(pins,separators=(',',':'),ensure_ascii=False).encode()).hexdigest()
    return stamp,[r[2] for r in rows],inwork[0]

def requeue_expired(db,turns,expected,*,now,max_attempts):
    stamp,events,job=inspect(db,turns)
    guard(stamp==expected,'resume checkpoint changed')
    thought,action,status,attempts,token,lease,available,desired,completed=job
    guard(type(max_attempts) is int and 0<attempts<max_attempts,'interrupted work has exhausted retries')
    expiry=dt.datetime.fromisoformat(lease.replace('Z','+00:00'))
    guard(expiry.tzinfo is not None and expiry<=now,'interrupted worker lease is still live')
    when=now.isoformat(timespec='microseconds')
    n=db.execute("""UPDATE memory_thought_work SET status='pending',lease_token=NULL,lease_until=NULL,available_at=?
        WHERE thought_id=? AND action=? AND status=? AND attempts=? AND lease_token=? AND lease_until=?
        AND desired_generation=? AND completed_generation=?""",
        (when,thought,action,status,attempts,token,lease,desired,completed)).rowcount
    guard(n==1,'exact work item changed before recovery')
    return events

def private_db(path):
    given=Path(path).absolute()
    guard(given==given.resolve(strict=True),'refuse symlink or noncanonical path')
    info=given.stat()
    parent=given.parent.stat()
    guard(stat.S_ISREG(info.st_mode) and info.st_nlink==1 and info.st_uid==os.getuid()
          and stat.S_ISDIR(parent.st_mode) and parent.st_uid==os.getuid() and (parent.st_mode&0o077)==0,
          'resume requires a disposable private database directory owned by the runner')
    return given

def checkpoint(path,turns):
    given=private_db(path)
    with sqlite3.connect(given.as_uri()+'?mode=ro',uri=True) as db:
        db.execute('BEGIN')
        stamp,events,_=inspect(db,turns)
    return dict(prefix=len(events),checkpoint=stamp,interrupted_consolidations=1)

def admit(path,turns,expected,max_attempts,*,eligible,now=None):
    given=private_db(path)
    fd=os.open(str(given)+'.worker.lock',os.O_RDWR|os.O_NOFOLLOW)
    with os.fdopen(fd,'rb') as lock:
        metadata=os.fstat(lock.fileno())
        guard(stat.S_ISREG(metadata.st_mode) and metadata.st_nlink==1 and metadata.st_uid==os.getuid(),
              'unsafe worker lock identity')
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise AssertionError('previous worker still holds the ordinary lock') from None
        with sqlite3.connect(given.as_uri()+'?mode=rw',uri=True) as db:
            db.execute('BEGIN IMMEDIATE')
            _,_,job=inspect(db,turns)
            guard(eligible(db,job[0]),'interrupted thought work is outside the native fixture cohort')
            events=requeue_expired(db,turns,expected,max_attempts=max_attempts,
                                   now=now if now is not None else dt.datetime.now(dt.timezone.utc))
    return events
