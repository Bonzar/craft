"""Private, opt-in App Server audit for one synthetic TEST session."""
from contextlib import closing
from functools import wraps
from copy import deepcopy
import time
import json
import os
from pathlib import Path
import re
import sqlite3
from uuid import uuid4

TEST_DB = Path('/srv/assertion-release/test/state/fictional.sqlite3')
SESSION = re.compile(r'kompus-serial-[a-z0-9-]{1,80}\Z')
MAX_BYTES = 524_288
MAX_RECORDS = 64


def audited_source(db, context_id, session):
    row = db.execute('SELECT id,session_id,actor,source FROM memory_raw_events WHERE id=?',
                     (context_id,)).fetchone()
    if row is None:
        query = db.execute('SELECT arguments FROM memory_interactive_queries WHERE id=?',
                           (context_id,)).fetchone()
        if not query:
            return None
        args = json.loads(query[0])
        row = db.execute('SELECT id,session_id,actor,source FROM memory_raw_events WHERE id=?',
                         (args.get('source_event_id'),)).fetchone()
    if not row or row[1] != session or row[2] != 'synthetic-eval-user':
        return None
    if not row[3].startswith('urn:craft:test:' + session + ':'):
        return None
    return row[0]


def start(database, context_id):
    from .diagnostic_privacy import restricted

    session = os.environ.get('ASSERTION_APP_SERVER_SERIAL_AUDIT_SESSION', '')
    if not SESSION.fullmatch(session) or restricted() or not isinstance(context_id, str):
        return None
    try:
        path = Path(database).resolve(strict=True)
        if path != TEST_DB:
            return None
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True, timeout=.3)) as db:
            event = audited_source(db, context_id, session)
        return Audit(path.with_suffix('.serial-audit'), session, event, context_id) if event else None
    except (OSError, sqlite3.Error, ValueError):
        return None


def _safe(value):
    from .app_server_transcript import _visible_text
    if isinstance(value, dict):
        return {k: '[redacted]' if re.fullmatch(
                   r'(?i)authorization|cookie|password|secret|api[_-]?key|access[_-]?token', k)
                else _safe(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [_safe(x) for x in value]
    if isinstance(value, str):
        # Keep program-issued graph identities, never bare token-like strings.
        if re.fullmatch(r'(?:thought|event)-[a-f0-9]{32,64}', value):
            return value
        return _visible_text(value)
    return value


class Audit:
    def __init__(self, directory, session, event, context_id):
        self.dir = directory
        self.record = {'session': session, 'event': event, 'context_id': context_id,
                       'turns': [], 'truncated': False}

    def add(self, role, operation, request):
        entry = {'role': role, 'operation': operation, 'input': deepcopy(request), 'tools': []}
        self.record['turns'].append(entry)
        return entry

    def save(self):
        from .app_server_transcript import _locked
        from .diagnostic_privacy import restricted
        if restricted() or not self.record['turns']:
            return
        fd = None
        try:
            payload = _safe(self.record)
            raw = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode()
            if len(raw) > MAX_BYTES:
                payload['turns'] = [{'role':row['role'],'operation':row['operation']}
                                    for row in payload['turns']]
                payload['truncated'] = True
                raw = json.dumps(payload).encode()
            self.dir.mkdir(mode=0o700, exist_ok=True)
            fd=os.open(self.dir, os.O_DIRECTORY|os.O_NOFOLLOW|os.O_RDONLY|os.O_CLOEXEC)
            st=os.fstat(fd)
            if st.st_uid != os.geteuid() or st.st_mode & 0o777 != 0o700:
                return
            with _locked(fd):
                prefix=self.record['session']+'-'
                keep = 0
                cutoff = time.time() - 24*60*60
                for name in os.listdir(fd):
                    if not re.fullmatch(r'kompus-serial-[a-z0-9-]{1,80}-[0-9a-f]{32}\.json', name):
                        continue
                    if os.stat(name, dir_fd=fd, follow_symlinks=False).st_mtime < cutoff:
                        os.unlink(name, dir_fd=fd)
                    else:
                        keep += 1
                if keep >= MAX_RECORDS:
                    return
                suffix=uuid4().hex
                name=prefix+suffix+'.json'
                temporary='.pending-'+suffix
                flags=os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_WRONLY|os.O_CLOEXEC
                try:
                    with os.fdopen(os.open(temporary, flags, 0o600, dir_fd=fd),'wb') as handle:
                        handle.write(raw)
                    os.rename(temporary, name, src_dir_fd=fd, dst_dir_fd=fd)
                finally:
                    try:
                        os.unlink(temporary, dir_fd=fd)
                    except FileNotFoundError:
                        pass
        except (OSError, ValueError, TypeError):
            # A recording issue must not change the processing result.
            pass
        finally:
            if fd is not None:
                os.close(fd)


def record_serial_turn(method):
    @wraps(method)
    def wrapped(self, request, *, tools, dispatch):
        audit=self.stats.get('serial_audit')
        if audit is None:
            return method(self, request, tools=tools, dispatch=dispatch)
        row=audit.add(self.role, request.get('operation'), request)
        def observed(message):
            result=dispatch(message)
            if message.get('method') == 'tools/call':
                row['tools'].append({'input':deepcopy(message.get('params')), 'output':deepcopy(result)})
            return result
        try:
            result=method(self,request,tools=tools,dispatch=observed)
        except Exception as error:
            row['error_type']=type(error).__name__
            raise
        row['output']=deepcopy(result)
        return result
    return wrapped
