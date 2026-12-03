"""Explicit isolated synthetic audit of model decisions in one native batch attempt.

No default runtime integration. Approved-worker test overlay only. Captures
structured model outputs; never request bodies, prompts, tool calls/results,
stdout or private agent items. Keep the established server audit gate unchanged.
"""
from contextvars import ContextVar
from functools import wraps
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
from uuid import uuid4

_FIXTURE_SHA="f9a41ae2e30ca89344979c8caf523124dbe16b6c5db24b6ff1db6eb50add3788"
_NAME=re.compile(r"[a-z0-9-]{1,44}\Z")
_RAW=re.compile(r"event-[0-9a-f]{16,128}\Z")
_ID=re.compile(r"(?:thought|event|batch)-[0-9a-f]{16,128}\Z")
_SHA=re.compile(r"[0-9a-f]{64}\Z")
_MAX_ROWS=72
_MAX_BYTES=192_000
_MAX_STRING=2400
_OPS={"construct","research","repair_structure","verify","repair","source_coverage",
      "source_coverage_repair","verify_target","verify_successor","revise_assertion",
      "review_assertion_revision"}
_TEXT={"text","question","feedback","repair_hint","hint"}
_NUM={"slot","option","accepted","support_fragments","retain_previous_time"}
_ID_FIELD={"thought_id","event_id","candidate_id","reuse_id","target_id"}
_NEST={"thoughts","objections","omissions"}
_ENUM={"verdict":{"same","different","ambiguous"},
       "reason":{"unsupported_claim","missing_meaning","scope_mismatch","not_durable"}}
_CURRENT=ContextVar("isolated_model_batch_evidence",default=None)
_CYCLE=ContextVar("isolated_model_cycle_evidence",default=None)


def _case(path, name):
    if not _NAME.fullmatch(name):
        raise ValueError("invalid synthetic case name")
    data=json.loads(Path(path).read_text(encoding="utf-8"))
    digest=hashlib.sha256(json.dumps(data,ensure_ascii=False,sort_keys=True,
                                      separators=(",",":")).encode()).hexdigest()
    if digest!=_FIXTURE_SHA or name not in data:
        raise ValueError("isolated model evidence requires the registered fixture")
    return "autocapture-fictional-"+name,tuple(tuple(i["text"] for i in b["items"]
        if i.get("visibility")!="internal") for b in data[name]["batches"])


def _admitted(rows, members, session, batches):
    prefix=tuple(text for batch in batches for text in batch)
    ends=[]; end=0
    for batch in batches:
        begin=end; end+=len(batch); ends.append((begin,end))
    if (len(rows) not in {end for _,end in ends} or tuple(row[3] for row in rows)!=prefix[:len(rows)]
            or any(not isinstance(r[0],str) or not _RAW.fullmatch(r[0])
                   or r[1]!=session or r[2]!=session for r in rows)):
        return None
    ids=tuple(r[0] for r in rows)
    if len(set(ids))!=len(ids):
        return None
    return next((n for n,(lo,hi) in enumerate(ends,1)
                 if hi<=len(ids) and ids[lo:hi]==tuple(members)),None)


def _enroll(worker, claims, session, batches, key):
    store=worker.queue.store
    path=Path(store.path).resolve(strict=True)
    if path.name!="synthetic-batches.sqlite3" or not path.is_relative_to(Path("/dev/shm")):
        return None
    with store.transaction() as db:
        rows=db.execute("SELECT id,session_id,scope,prompt FROM memory_raw_events "
                       "ORDER BY rowid LIMIT ?",(sum(map(len,batches))+1,)).fetchall()
    members=[claim.job.event_id for claim in claims]
    batch_id=worker.capture_batch_id
    number=_admitted(rows,members,session,batches)
    if (number is None or not isinstance(batch_id,str) or not _SHA.fullmatch(batch_id)
            or type(key) is not tuple or len(key)!=2 or key[0]!=batch_id
            or type(key[1]) is not int or not 0<key[1]<1_000_000):
        return None
    return path.parent, {"session":session,"batch_id":batch_id,"batch_attempt":key[1],
                         "number":number,"members":members,
                         "_admitted_raw":[r[0] for r in rows]}


def _visible(value, sanitize):
    if not isinstance(value,str) or len(value)>_MAX_STRING or "INTERNAL_TEST_SENTINEL" in value:
        return None
    result=sanitize(value)
    return result if isinstance(result,str) and len(result)<=_MAX_STRING else None


def _result(value, sanitize, depth=0):
    if type(value) is not dict or depth>3:
        return {}
    result={}
    for key,item in list(value.items())[:32]:
        if key in _TEXT:
            text=_visible(item,sanitize)
            if text is not None:
                result[key]=text
        elif key in _NUM:
            if type(item) in (int,bool) and (type(item) is bool or 0<=item<10000):
                result[key]=item
            elif type(item) is list and len(item)<=64 and all(type(n) is int and 0<=n<10000 for n in item):
                result[key]=item
        elif key in _ID_FIELD and (item is None or isinstance(item,str) and _ID.fullmatch(item)):
            result[key]=item
        elif key in _ENUM and isinstance(item,str) and item in _ENUM[key]:
            result[key]=item
        elif key in _NEST and type(item) is list and len(item)<=32:
            result[key]=[_result(part,sanitize,depth+1) for part in item]
        elif isinstance(key,str) and re.fullmatch(r"[0-9]{1,4}",key) and type(item) is dict:
            # The repair API returns replacement drafts keyed by original slot.
            result[key]=_result(item,sanitize,depth+1)
    return result


class Attempt:
    def __init__(self, context, sink, sanitize):
        self.context=dict(context)
        self.admitted_raw=set(self.context.pop("_admitted_raw",context["members"]))
        self.sink,self.sanitize=sink,sanitize
        self.index,self.written,self.cycles=0,0,0

    def write(self, stage, **fields):
        if self.index>=_MAX_ROWS:
            return
        self.index+=1
        row=dict(self.context,stage=stage,seq=self.index,**fields)
        cycle=_CYCLE.get()
        if cycle is not None:
            row["cycle"]=cycle
        raw=(json.dumps(row,ensure_ascii=False,separators=(",",":"))+"\n").encode()
        if self.written+len(raw)>_MAX_BYTES:
            return
        self.written+=len(raw)
        try:
            self.sink(raw)
        except OSError:
            pass  # Audit failure cannot change the batch result.

    def model(self, role, operation, result, digest=None, error=None):
        if role not in ("generator","reviewer") or operation not in _OPS:
            return
        fields={"role":role,"operation":operation}
        if isinstance(digest,str) and _SHA.fullmatch(digest):
            fields["snapshot"]=digest
        if error is None:
            fields["output"]=_result(result,self.sanitize)
        else:
            fields["error"]=type(error).__name__
        self.write("model",**fields)

    def reviewed(self, label, rows, digest=None, event_id=None):
        drafts=[]
        for draft,bases in rows[:32]:
            item=_result(draft,self.sanitize)
            grounds=[]
            for b in bases[:32]:
                raw=b.get("event_id")
                thought, version=b.get("thought_id"),b.get("version")
                if isinstance(raw,str) and raw in self.admitted_raw:
                    grounds.append({"event_id":raw})
                elif isinstance(thought,str) and _ID.fullmatch(thought) and type(version) is int:
                    grounds.append({"thought_id":thought,"version":version})
            drafts.append(dict(item,basis=grounds))
        fields={"drafts":drafts}
        if isinstance(digest,str) and _SHA.fullmatch(digest):
            fields["snapshot"]=digest
        if isinstance(event_id,str) and event_id in self.admitted_raw:
            fields["event_id"]=event_id
        self.write(label,**fields)


def _open_writer(parent):
    directory=parent/"isolated-model-evidence"
    directory.mkdir(mode=0o700,exist_ok=True)
    fd=os.open(directory,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC)
    try:
        st=os.fstat(fd)
        if st.st_uid!=os.geteuid() or st.st_mode&0o777!=0o700 or len(os.listdir(fd))>=64:
            raise OSError("isolated evidence directory unsuitable")
        return os.open(uuid4().hex+".jsonl",os.O_WRONLY|os.O_CREAT|os.O_EXCL|
                       os.O_NOFOLLOW|os.O_CLOEXEC,0o600,dir_fd=fd)
    finally:
        os.close(fd)


def install(fixture_path, case):
    """Install after native-eval worker instrumentation, only in its work process."""
    try:
        from prototypes.assertion_memory.capture_batch_attempt import current_batch_attempt
    except ImportError:
        return False  # Without the shared fence, do not capture any model text.
    from prototypes.assertion_memory.app_server_transcript import _visible_text
    from prototypes.assertion_memory.frozen_application_cycle import FrozenApplicationCycle
    from prototypes.assertion_memory.frozen_single_source import FrozenSingleSource
    from prototypes.assertion_memory.thought_processing import TracedThoughtWorker
    from prototypes.assertion_memory import capture_question_research

    session,batches=_case(fixture_path,case)
    original_window=TracedThoughtWorker._publish_source_window
    original_turn=FrozenApplicationCycle._turn
    original_review=FrozenSingleSource.review
    original_enter=FrozenApplicationCycle.__enter__
    original_exit=FrozenApplicationCycle.__exit__
    original_prepare=capture_question_research.prepare_assertion
    if getattr(original_window,"_isolated_model_evidence",False):
        raise RuntimeError("isolated model evidence already installed")

    @wraps(original_window)
    def window(worker,claims,*a,**kw):
        try:
            admitted=_enroll(worker,claims,session,batches,current_batch_attempt())
            if admitted is not None:
                parent,context=admitted
                fd=_open_writer(parent)
        except (OSError,ValueError,TypeError,sqlite3.Error):
            admitted=None
        if admitted is None:
            return original_window(worker,claims,*a,**kw)
        def sink(raw):
            view=memoryview(raw)
            while view:
                count=os.write(fd,view)
                if count<=0:
                    raise OSError("audit writer stalled")
                view=view[count:]
        attempt=Attempt(context,sink,_visible_text)
        token=_CURRENT.set(attempt)
        attempt.write("batch_open")
        try:
            result=original_window(worker,claims,*a,**kw)
        except Exception as error:
            attempt.write("batch_error",error=type(error).__name__)
            raise
        else:
            attempt.write("batch_returned")
            return result
        finally:
            _CURRENT.reset(token)
            try:
                os.close(fd)
            except OSError:
                pass

    def turn(model,broker,request):
        attempt=_CURRENT.get()
        if attempt is None:
            return original_turn(model,broker,request)
        role=getattr(model,"role",None)
        operation=request.get("operation")
        digest=request.get("snapshot_sha256")
        try:
            result=original_turn(model,broker,request)
        except Exception as error:
            attempt.model(role,operation,None,digest,error)
            raise
        attempt.model(role,operation,result,digest)
        return result

    @wraps(original_review)
    def review(adapter,cycle,envelope,catalog,body,*a,**kw):
        attempt=_CURRENT.get()
        result=original_review(adapter,cycle,envelope,catalog,body,*a,**kw)
        if attempt is not None:
            attempt.reviewed("reviewed",result,digest=envelope.digest)
        return result

    @wraps(original_enter)
    def enter(cycle):
        result=original_enter(cycle)
        attempt=_CURRENT.get()
        if attempt is not None:
            attempt.cycles+=1
            cycle._isolated_evidence_cycle=_CYCLE.set(attempt.cycles)
        return result

    @wraps(original_exit)
    def exit_(cycle,*exc):
        try:
            return original_exit(cycle,*exc)
        finally:
            token=getattr(cycle,"_isolated_evidence_cycle",None)
            if token is not None:
                _CYCLE.reset(token)
                cycle._isolated_evidence_cycle=None

    @wraps(original_prepare)
    def prepare(engine,event,*a,**kw):
        result=original_prepare(engine,event,*a,**kw)
        attempt=_CURRENT.get()
        if attempt is not None:
            rows=result.verified
            if result.reused is not None:
                rows=[({"text":result.reused.text},result.reused.bases)]
            attempt.reviewed("prepared",rows,event_id=event.id)
        return result

    window._isolated_model_evidence=True
    TracedThoughtWorker._publish_source_window=window
    FrozenApplicationCycle._turn=staticmethod(turn)
    FrozenApplicationCycle.__enter__=enter
    FrozenApplicationCycle.__exit__=exit_
    FrozenSingleSource.review=review
    capture_question_research.prepare_assertion=prepare
    return True
