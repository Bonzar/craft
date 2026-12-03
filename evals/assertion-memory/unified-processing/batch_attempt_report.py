"""Read-only operator view of one native batch, joined strictly by batch and attempt."""
import argparse
import json
import os
import stat
from pathlib import Path
import re
import sqlite3

# Batch IDs are normally 64 hex; existing administrative IDs also allow safe labels.
_ID = re.compile(r"[A-Za-z0-9._:-]{1,160}\Z")
_LABEL = re.compile(r"[A-Za-z0-9._:-]{1,100}\Z")
_MODEL_LIMIT = 512_000
_MODEL_STAGES = {"model","reviewed","prepared","batch_open","batch_returned","batch_error"}
_MODEL_SESSION = re.compile(r"autocapture-fictional-[a-z0-9-]{1,80}\Z")
_RECORD_FILE = re.compile(r"[0-9a-f]{32}\.jsonl\Z")
_SNAPSHOT = re.compile(r"[0-9a-f]{64}\Z")
_ISO_TIME = re.compile(r"[0-9T:+.Z\-]{10,40}\Z")


def _label(x):
    return x if type(x) is str and _LABEL.fullmatch(x) else None


def _integer(x):
    return x if type(x) is int and x >= 0 else None


def read_batch(db, batch_id):
    """The database may have only legacy native receipts or fully structured audit."""
    if type(batch_id) is not str or not _ID.fullmatch(batch_id):
        raise ValueError("invalid batch ID")
    row = db.execute(
        'SELECT state, error_code FROM memory_capture_batches WHERE batch_id=?',
        (batch_id,)).fetchone()
    if row is None:
        raise LookupError("batch not found")
    members = db.execute(
        """SELECT m.ordinal, j.status, j.phase
         FROM memory_capture_batch_members m
         LEFT JOIN memory_capture_jobs j ON j.event_id=m.event_id
         WHERE m.batch_id=? ORDER BY m.ordinal""", (batch_id,)
    ).fetchall()
    active = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_capture_batch_attempt_events'"
    ).fetchone()
    attempts = {}
    if active:
        fields = {i[1] for i in db.execute("PRAGMA table_info(memory_capture_batch_attempt_events)")}
        required = ("attempt", "stage", "outcome", "category")
        if not set(required).issubset(fields):
            raise ValueError("unrecognized save audit schema")
        extra = tuple(k for k in ("expected_version","observed_version","recorded_at") if k in fields)
        cols = required + extra
        order = "id" if "id" in fields else "rowid"
        for record in db.execute(
            f"SELECT {','.join(cols)} FROM memory_capture_batch_attempt_events WHERE batch_id=? ORDER BY {order}",
            (batch_id,)):
            source = dict(zip(cols, record))
            attempt = _integer(source.pop("attempt"))
            if not attempt:
                continue
            entry = {k:_label(source[k]) for k in ("stage","outcome","category")}
            entry.update({k:_integer(source[k]) for k in ("expected_version","observed_version") if k in source})
            ts=source.get("recorded_at")
            if isinstance(ts,str) and _ISO_TIME.fullmatch(ts):
                entry["recorded_at"]=ts
            if len(attempts.setdefault(attempt, [])) >= 60:
                raise ValueError("save audit exceeds per-attempt limit")
            attempts[attempt].append(entry)
    return {
        "batch_id": batch_id,
        "state": _label(row[0]), "error_code": _label(row[1]),
        "save_audit": "recorded" if attempts else "not_recorded",
        "members": [{"ordinal": _integer(n),"status": _label(status),"phase": _label(phase)}
                    for n, status, phase in members],
        "attempts": [{"attempt": n, "save": e, "model": []} for n,e in sorted(attempts.items())],
    }


def _owned_exact(st, mode, kind):
    return st.st_uid == os.geteuid() and stat.S_IMODE(st.st_mode) == mode and kind(st.st_mode)


def _records_from_protected_dir(directory):
    """Read bounded, private files with no symlink following. No network or writes."""
    try:
        dirfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return
    try:
        if not _owned_exact(os.fstat(dirfd), 0o700, stat.S_ISDIR):
            raise PermissionError("model evidence directory is not private")
        files = sorted(n for n in os.listdir(dirfd) if _RECORD_FILE.fullmatch(n))
        if len(files) > 64:
            raise ValueError("model evidence exceeds file count limit")
        for filename in files:
            try:
                fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK,
                             dir_fd=dirfd)
            except FileNotFoundError:
                continue
            with os.fdopen(fd, 'rb') as source:
                st=os.fstat(source.fileno())
                if (not _owned_exact(st, 0o600, stat.S_ISREG) or st.st_nlink!=1
                        or st.st_size > _MODEL_LIMIT):
                    raise PermissionError("model evidence is not a bounded private regular file")
                data=source.read(_MODEL_LIMIT+1)
            if len(data)>_MODEL_LIMIT:
                raise ValueError("model evidence exceeded read limit")
            # A writer may have left an incomplete last line; do not infer a verdict.
            for line in data.splitlines(keepends=True):
                if not line.endswith(b'\n'):
                    continue
                try:
                    row=json.loads(line)
                except (ValueError,UnicodeError):
                    continue
                if isinstance(row,dict):
                    yield row
    finally:
        os.close(dirfd)


def join_model_records(data, session, rows):
    """Strict join; model details appear only for the selected synthetic batch."""
    if type(session) is not str or not _MODEL_SESSION.fullmatch(session):
        raise ValueError("exact synthetic session is required")
    grouped = {e['attempt']:e for e in data['attempts']}
    count=0
    for row in rows:
        stage=row.get('stage'); attempt=row.get('batch_attempt')
        if (row.get('batch_id')!=data['batch_id'] or row.get('session')!=session
                or type(attempt) is not int or attempt not in (1,2) or stage not in _MODEL_STAGES):
            continue
        preview={'stage':stage, 'seq':_integer(row.get('seq'))}
        for key in ('role','operation','error_type','mode','event_id'):
            value=_label(row.get(key))
            if value is not None:
                preview[key]=value
        cycle=_integer(row.get('cycle'))
        if cycle is not None:
            preview['cycle']=cycle
        snap=row.get('snapshot')
        if isinstance(snap,str) and _SNAPSHOT.fullmatch(snap):
            preview['snapshot']=snap
        if stage=='model' and 'output' in row:
            preview['output']=row['output']
        if stage in ('reviewed','prepared') and isinstance(row.get('drafts'),list):
            preview['drafts']=row['drafts']
        target=grouped.setdefault(attempt,{'attempt':attempt,'save':[],'model':[]})
        if len(target['model'])>=160:
            raise ValueError("model evidence exceeds per-attempt limit")
        target['model'].append(preview)
        count+=1
    data['attempts']=[grouped[x] for x in sorted(grouped)]
    for attempt in data['attempts']:
        attempt['model'].sort(key=lambda row:(row['seq'] is None,row['seq'] or 0))
    data['model_audit']="recorded" if count else "not_recorded"
    return data


def _static_file(p):
    """The report only opens the explicitly selected SQLite database read-only."""
    p=Path(p)
    if p.is_symlink() or not p.is_file():
        raise ValueError("expected an ordinary local database file")
    return p.resolve(strict=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--batch-id", required=True)
    parser.add_argument("--synthetic-session", help="explicitly include protected fictional model output")
    args = parser.parse_args()
    file = _static_file(args.db)
    with sqlite3.connect(file.as_uri()+"?mode=ro", uri=True) as db:
        data=read_batch(db,args.batch_id)
        if args.synthetic_session:
            if file.name!="synthetic-batches.sqlite3" or not file.is_relative_to(Path("/dev/shm")):
                raise PermissionError("model text is only available for the isolated synthetic database")
            native=db.execute("SELECT session_id FROM memory_capture_batches WHERE batch_id=?",
                              (args.batch_id,)).fetchone()
            if native is None or native[0]!=args.synthetic_session:
                raise PermissionError("not the explicitly approved fictional session")
            join_model_records(data,args.synthetic_session,
                               _records_from_protected_dir(file.parent/"isolated-model-evidence"))
        else:
            data["model_audit"]="not_requested"
    print(json.dumps(data,ensure_ascii=False,indent=2))


if __name__=="__main__":
    main()
