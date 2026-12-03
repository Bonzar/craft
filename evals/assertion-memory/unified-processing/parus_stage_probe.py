"""Diagnostics only: trace the official Parus fixture through native review.

Call install(fixture_path) explicitly from a synthetic worker's sitecustomize.
This probe cannot enable model work or change drafts. No raw bodies, model
envelopes, prompts, or guesses about other sessions are ever printed.
"""
from contextvars import ContextVar
from functools import wraps
import hashlib
import json
from pathlib import Path
import re

_SESSION="autocapture-fictional-code-development"
_FIXTURE_SHA="0980315dfe0ab8023bd41b3bea039d12d4aef7ead5d64714a93036b9b579932a"
_ID=re.compile(r"(?:event|thought|batch)-[0-9a-f]{16,128}\Z")
_MAX_DRAFTS=24
_MAX_TEXT=2200
_ACTIVE=ContextVar("parus_stage_probe_window",default=None)
_CONSTRUCT=ContextVar("parus_stage_probe_construct",default=False)


def _fixture(path):
    case=json.loads(Path(path).read_text(encoding="utf-8"))["code-development"]
    digest=hashlib.sha256(json.dumps(case,sort_keys=True,separators=(",",":"),
                                      ensure_ascii=False).encode()).hexdigest()
    if digest!=_FIXTURE_SHA:
        raise ValueError("Parus probe requires the exact official synthetic fixture")
    return tuple(tuple(item["text"] for item in row["items"] if item.get("visibility")!="internal")
                 for row in case["batches"])


def _scope(rows, event_ids, groups):
    """The entire native DB seen by this worker must be a known fixture prefix."""
    texts=tuple(row[3] for row in rows)
    allowed=set()
    windows=[]
    for group in groups:
        start=len(allowed)
        allowed.update(group)
        # Assistant utterances in this fixture are all distinct.
        windows.append((start,len(allowed)))
    complete=tuple(text for group in groups for text in group)
    if not rows or texts!=complete[:len(rows)] or len(rows) not in {end for _,end in windows}:
        return None
    known=tuple(row[0] for row in rows)
    if (len(set(known))!=len(known) or
        any(not _ID.fullmatch(row[0]) or row[1]!=_SESSION or row[2]!=_SESSION for row in rows)):
        return None
    for batch,(start,end) in enumerate(windows,1):
        if end<=len(known) and known[start:end]==tuple(event_ids):
            return {"batch":batch,"known":frozenset(known),"members":tuple(event_ids)}
    return None


def _grounds(bases, known):
    found=[]
    for basis in (bases if isinstance(bases,(list,tuple)) else ())[:32]:
        if not isinstance(basis,dict):
            continue
        if basis.get("event_id") in known:
            found.append({"event_id":basis["event_id"]})
        key,version=basis.get("thought_id"),basis.get("version")
        if isinstance(key,str) and key.startswith("thought-") and _ID.fullmatch(key) and type(version) is int and version>0:
            found.append({"thought_id":key,"version":version})
    return found


def _summary(draft,bases,known):
    value=draft.get("text") if isinstance(draft,dict) else getattr(draft,"text",None)
    if not isinstance(value,str) or len(value)>_MAX_TEXT or "INTERNAL_TEST_SENTINEL" in value:
        return None
    return {"text":value,"grounds":_grounds(bases,known)}


def _construct_rows(body,catalog,known):
    if not isinstance(body,dict) or not isinstance(body.get("thoughts"),list):
        return []
    refs={fragment.option:catalog.bases[fragment.record_index] for fragment in catalog.fragments}
    result=[]
    for draft in body["thoughts"][:_MAX_DRAFTS]:
        if not isinstance(draft,dict):
            continue
        options=draft.get("support_fragments")
        bases=[refs[o] for o in options[:32] if type(o) is int and o in refs] if isinstance(options,list) else []
        row=_summary(draft,bases,known)
        if row is not None:
            result.append(row)
    return result


def _bound_rows(rows,known):
    out=[]
    for draft,bases in rows[:_MAX_DRAFTS]:
        row=_summary(draft,bases,known)
        if row is not None:
            out.append(row)
    return out


def _emit(stage,context,rows,source_id=None,mode=None):
    record={k:context[k] for k in ("batch","members")}
    record.update(probe="parus-stage",stage=stage,drafts=rows)
    if source_id in context["known"]:
        record["event_id"]=source_id
    if mode is not None:
        record["mode"]=mode
    print(json.dumps(record,ensure_ascii=False,separators=(",",":")),flush=True)


def _enroll(worker,claims,groups):
    store=worker.queue.store
    try:
        path=Path(store.path).resolve(strict=True)
    except (OSError,TypeError):
        return None
    if path.name!="synthetic-batches.sqlite3" or not path.is_relative_to(Path("/dev/shm")):
        return None
    expected=sum(map(len,groups))
    with store.transaction() as db:
        rows=db.execute("SELECT id,session_id,scope,prompt FROM memory_raw_events "
                        "ORDER BY rowid LIMIT ?",(expected+1,)).fetchall()
    return _scope(rows,[claim.job.event_id for claim in claims],groups)


def install(fixture_path):
    from prototypes.assertion_memory import capture_question_research as query
    from prototypes.assertion_memory.frozen_single_source import FrozenSingleSource
    from prototypes.assertion_memory.thought_processing import TracedThoughtWorker

    groups=_fixture(fixture_path)
    original_window=TracedThoughtWorker._publish_source_window
    original_extract=FrozenSingleSource.extract_sources
    original_review=FrozenSingleSource.review
    original_prepare=query.prepare_assertion
    if getattr(original_window,"_parus_stage_probe",False):
        raise RuntimeError("Parus stage probe already installed")

    @wraps(original_window)
    def window(worker,claims,*a,**kw):
        context=_enroll(worker,claims,groups)
        token=_ACTIVE.set(context)
        try:
            return original_window(worker,claims,*a,**kw)
        finally:
            _ACTIVE.reset(token)

    @wraps(original_extract)
    def extract(self,events,*a,**kw):
        context=_ACTIVE.get()
        scoped=bool(context and tuple(e.id for e in events)==context["members"])
        token=_CONSTRUCT.set(scoped)
        try:
            return original_extract(self,events,*a,**kw)
        finally:
            _CONSTRUCT.reset(token)

    @wraps(original_review)
    def review(self,cycle,envelope,catalog,body,*a,**kw):
        context=_ACTIVE.get()
        traced=_CONSTRUCT.get() and context is not None and kw.get("allow_non_durable") is True \
            and kw.get("question") is None
        if traced:
            _emit("construct",context,_construct_rows(body,catalog,context["known"]))
        try:
            resolved=original_review(self,cycle,envelope,catalog,body,*a,**kw)
        except Exception as error:
            if traced:
                _emit("after_source_coverage",context,[],mode="raised:"+type(error).__name__)
            raise
        if traced:
            _emit("after_source_coverage",context,_bound_rows(resolved,context["known"]))
        return resolved

    @wraps(original_prepare)
    def prepare(engine,event,*a,**kw):
        context=_ACTIVE.get()
        traced=bool(context and event.id in context["members"] and event.session_id==_SESSION)
        try:
            result=original_prepare(engine,event,*a,**kw)
        except Exception as error:
            if traced:
                _emit("after_prepare_assertion",context,[],event.id,"raised:"+type(error).__name__)
            raise
        if traced:
            if result.reused is None:
                rows=_bound_rows(result.verified,context["known"])
                mode="update" if result.target is not None else "insert"
            else:
                row=_summary(result.reused,result.reused.bases,context["known"])
                rows=[row] if row is not None else []
                mode="reuse"
            _emit("after_prepare_assertion",context,rows,event.id,mode)
        return result

    window._parus_stage_probe=True
    TracedThoughtWorker._publish_source_window=window
    FrozenSingleSource.extract_sources=extract
    FrozenSingleSource.review=review
    query.prepare_assertion=prepare
