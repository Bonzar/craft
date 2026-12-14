"""Owner-authorized record corrections are overlays, not thought versions.

No transport is registered here. The caller must separately authenticate an
owner and bind the requested patch to that authority.
"""
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .event_time import FIELD, TIME, is_calendar_day
from .thought_store import ThoughtConflict
from .thought_payload import decode_payload

TABLE = 'memory_thought_corrections'
PATH = '/api/v1/graph-nodes/correct'
PREPARE_PATH = PATH + '/prepare'
RECHECKS = 'memory_thought_correction_rechecks'
KEY = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:@/-]{0,255}')


def _wire(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'))


def _calendar(value):
    if value is None:
        return None
    if type(value) is not dict or set(value) - {'date', 'time', 'timezone', 'part_of_day'}:
        raise ValueError('invalid event time correction')
    day, minute, zone, part = (value.get(k) for k in ('date','time','timezone','part_of_day'))
    if not is_calendar_day(day):
        raise ValueError('event date must be an ISO calendar day')
    if minute is not None and (type(minute) is not str or not TIME.fullmatch(minute) or zone is None):
        raise ValueError('exact local minute requires a timezone')
    if part is not None and (type(part) is not str or not part.strip() or len(part) > 64):
        raise ValueError('invalid part of day')
    if zone is not None:
        try:
            ZoneInfo(zone)
        except (TypeError, ValueError, ZoneInfoNotFoundError):
            raise ValueError('invalid event timezone') from None
    return {'date': day, 'time': minute, 'timezone': zone, 'part_of_day': part}


def _decode(row):
    if row is not None:
        return {'correction_revision':row[0], 'verified_owner':row[1],
            'corrected_at':row[2], 'material':json.loads(row[3]), 'field_evidence':json.loads(row[4])}


def _exists(c):
    return c.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (TABLE,)).fetchone() is not None



def legacy_pins_cross_owner_correction(db, pins):
    """Keep unchanged raw/semantic pins from certifying current corrected material."""
    initial=[(b['thought_id'],b['version']) for b in pins if 'thought_id' in b]
    if not initial or not _exists(db):
        return False
    return db.execute(f"""
        WITH RECURSIVE support(id,ver) AS (
            SELECT json_extract(value,'$[0]'),json_extract(value,'$[1]') FROM json_each(?)
            UNION
            SELECT json_extract(ref.value,'$.thought_id'),json_extract(ref.value,'$.version')
              FROM support AS s
              JOIN memory_thought_versions AS v ON v.thought_id=s.id AND v.version=s.ver
              JOIN json_each(v.payload,'$.bases') AS ref
             WHERE json_type(ref.value,'$.thought_id')='text'
               AND json_type(ref.value,'$.version')='integer'
        )
        SELECT 1 FROM support AS s JOIN {TABLE} AS x
          ON x.thought_id=s.id AND x.thought_version=s.ver LIMIT 1
        """,(_wire(initial),)).fetchone() is not None


def verify_derived_owner_pins(thoughts,db,pins):
    """Commit-time check for exact nested owner evidence on a normal graph update."""
    initial=[(b['thought_id'],b['version']) for b in pins if 'thought_id' in b]
    if not initial or not _exists(db):
        return
    from .correction_refresh_evidence import catalog_reader
    rows=db.execute("""
        WITH RECURSIVE support(id,ver) AS (
          SELECT json_extract(value,'$[0]'),json_extract(value,'$[1]') FROM json_each(?)
          UNION
          SELECT json_extract(ref.value,'$.thought_id'),json_extract(ref.value,'$.version')
            FROM support AS s
            JOIN memory_thought_versions AS v ON v.thought_id=s.id AND v.version=s.ver
            JOIN json_each(v.payload,'$.bases') AS ref
           WHERE json_type(ref.value,'$.thought_id')='text'
             AND json_type(ref.value,'$.version')='integer'
        )
        SELECT v.payload FROM support AS s JOIN memory_thought_versions AS v
          ON v.thought_id=s.id AND v.version=s.ver
         WHERE EXISTS (SELECT 1 FROM json_each(v.payload,'$.bases') AS ref
                        WHERE json_type(ref.value,'$.owner_correction')='object')
        """,(_wire(initial),)).fetchall()
    for row in rows:
        for basis in decode_payload(row[0])['bases']:
            if (address:=basis.get('owner_correction')) is not None:
                try:
                    catalog_reader(thoughts,db,lane=address['lane'],scope=address['scope'])(basis)
                except (ValueError,ThoughtConflict) as exc:
                    raise ThoughtConflict('Derived owner correction evidence changed before checked publication') from exc


def select(c, thought_id, semantic_version, revision=None):
    if revision is not None and (type(revision) is not int or revision < 0):
        raise ValueError('invalid correction pin')
    if revision == 0:
        return None
    result = None
    if _exists(c):
        fields = 'revision,verified_owner,corrected_at,material,field_evidence'
        where = 'thought_id=? AND thought_version=?'
        args=(thought_id,semantic_version) if revision is None else (thought_id,semantic_version,revision)
        clause=' ORDER BY revision DESC LIMIT 1' if revision is None else ' AND revision=?'
        result = _decode(c.execute(f'SELECT {fields} FROM {TABLE} WHERE {where}{clause}', args).fetchone())
    if revision is not None and result is None:
        raise ValueError('unknown correction pin')
    return result


def effective(thought, correction):
    if correction is None:
        return thought
    material = correction['material']
    metadata = dict(thought.metadata)
    metadata.pop('verification', None)
    metadata['owner_correction'] = {k:v for k,v in correction.items() if k!='material'}
    if FIELD in material:
        if material[FIELD] is None:
            metadata.pop(FIELD, None)
        else:
            metadata[FIELD] = material[FIELD]
    return replace(thought, text=material.get('text', thought.text), metadata=metadata)


def record(thoughts, *, thought_id, expected_version, expected_correction_revision,
           request_id, authorized_actor, changes, authority_event_id=None, signed_basis=None):
    if any(type(x) is not str or not KEY.fullmatch(x)
           for x in (thought_id, request_id, authorized_actor)):
        raise ValueError('invalid correction identity')
    if (signed_basis is None and (type(authority_event_id) is not str or not KEY.fullmatch(authority_event_id))
            or signed_basis is not None and authority_event_id is not None):
        raise ValueError('invalid correction identity')
    if (type(expected_version) is not int or expected_version < 1 or
            type(expected_correction_revision) is not int or expected_correction_revision < 0):
        raise ValueError('invalid correction fence')
    if type(changes) is not dict or not changes or set(changes)-{'text',FIELD}:
        raise ValueError('correction may change only text and event time')
    patch=dict(changes)
    if 'text' in patch and (type(patch['text']) is not str or not patch['text'].strip()
                            or len(patch['text']) > 16000):
        raise ValueError('invalid correction text')
    if FIELD in patch:
        patch[FIELD]=_calendar(patch[FIELD])
    fingerprint=hashlib.sha256(_wire([thought_id,expected_version,expected_correction_revision,
        authorized_actor,authority_event_id,signed_basis,patch]).encode()).hexdigest()
    with thoughts.store.transaction(write=True) as c:
        c.execute(f"""CREATE TABLE IF NOT EXISTS {TABLE}(
            thought_id TEXT NOT NULL,thought_version INTEGER NOT NULL,revision INTEGER NOT NULL,
            request_id TEXT NOT NULL UNIQUE,request_hash TEXT NOT NULL,verified_owner TEXT NOT NULL,
            corrected_at TEXT NOT NULL,material TEXT NOT NULL,field_evidence TEXT NOT NULL,
            PRIMARY KEY(thought_id,thought_version,revision),
            FOREIGN KEY(thought_id,thought_version) REFERENCES memory_thought_versions(thought_id,version))""")
        c.execute(f"""CREATE TABLE IF NOT EXISTS {RECHECKS}(
            thought_id TEXT NOT NULL,thought_version INTEGER NOT NULL,correction_revision INTEGER NOT NULL,
            dependent_id TEXT NOT NULL,PRIMARY KEY(thought_id,thought_version,correction_revision,dependent_id))""")
        old = c.execute(f'SELECT request_hash,revision,verified_owner,corrected_at,material,field_evidence '
                        f'FROM {TABLE} WHERE request_id=?',(request_id,)).fetchone()
        if old:
            if old[0]!=fingerprint:
                raise ThoughtConflict('correction request identity already used')
            return _decode(old[1:])
        current=thoughts.get(thought_id)
        if current is None or (current.id,current.version)!=(thought_id,expected_version):
            raise ThoughtConflict('correction only applies to the expected current card')
        prior=select(c,thought_id,expected_version)
        if (prior['correction_revision'] if prior else 0)!=expected_correction_revision:
            raise ThoughtConflict('correction changed')
        if signed_basis is None:
            raw=c.execute('SELECT actor,metadata FROM memory_raw_events WHERE id=?',(authority_event_id,)).fetchone()
            if not raw or raw[0]!=authorized_actor or decode_payload(raw[1]).get('role')!='user':
                raise ValueError('correction must cite a visible owner message')
        material={**(prior['material'] if prior else {}),**patch}
        fields={**(prior['field_evidence'] if prior else {}),
                **{key:signed_basis if signed_basis is not None else authority_event_id for key in patch}}
        stamp=datetime.now(timezone.utc).isoformat()
        revision=expected_correction_revision+1
        c.execute(f'INSERT INTO {TABLE} VALUES(?,?,?,?,?,?,?,?,?)',
            (thought_id,expected_version,revision,request_id,fingerprint,authorized_actor,stamp,
             _wire(material),_wire(fields)))
        c.execute(f'INSERT INTO {RECHECKS} SELECT ?,?,?,dependent_id FROM memory_thought_dependencies WHERE dependency_id=?',
                  (thought_id,expected_version,revision,thought_id))
        return _decode((revision,authorized_actor,stamp,_wire(material),_wire(fields)))


class CurrentCardProjection:
    """Project latest correction for current discovery, never for old span pins."""
    def __init__(self, projection, connection):
        self._base,self._connection=projection,connection
        self._corrections={}
        self._source_policy_memo={}
        self._enabled=_exists(connection)

    def __getattr__(self, name):
        return getattr(self._base,name)

    def correction(self, thought_id, version):
        if not self._enabled:return None
        key=(thought_id,version)
        if key not in self._corrections:
            self._corrections[key]=select(self._connection,*key)
        return self._corrections[key]

    def get(self, thought_id, version=None):
        original=self._base.get(thought_id,version)
        return effective(original,self.correction(original.id,original.version)) if version is None and original else original

    def index_entries(self):
        result=[dict(row) for row in self._base.index_entries()]
        for row in result:
            correction=self.correction(row['id'],row['version'])
            if correction and 'text' in correction['material']:
                row['text']=correction['material']['text']
        return result

    def questions(self, thought):
        original=self._base.get(thought.id)
        return self._base.questions(original) if original else []
