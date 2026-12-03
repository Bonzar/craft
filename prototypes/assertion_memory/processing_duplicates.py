"""Accept duplicate *candidates*, never decisions, from a scoped agent."""
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from time import time
from uuid import uuid4

from .processing_control import paused
from .thought_store import ThoughtConflict

MAX_CANDIDATES = 16
MAX_TRIES = 5
SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_thought_pair_reviews (
    id TEXT PRIMARY KEY, left_id TEXT NOT NULL, right_id TEXT NOT NULL,
    left_version INTEGER NOT NULL, right_version INTEGER NOT NULL,
    status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
    available_at REAL NOT NULL, lease_token TEXT, lease_until REAL,
    outcome TEXT, session_id TEXT, added_at TEXT, UNIQUE(left_id,right_id),
    CHECK(left_id < right_id),
    CHECK(status IN ('pending','running','completed','failed'))
)
"""

@dataclass(frozen=True)
class Pair:
    left_id: str
    left_version: int
    right_id: str
    right_version: int


def parse_candidates(items, opened, *, own_pair=None):
    """Untrusted optional side-channel cannot derail the main answer."""
    if not isinstance(items, list):
        return ()
    result = {}
    for raw in items[:MAX_CANDIDATES]:
        if not isinstance(raw, list) or len(raw) != 2:
            continue
        pins = []
        for ref in raw:
            if (type(ref) is not dict or set(ref) != {'id', 'version'} or
                    not isinstance(ref['id'], str) or type(ref['version']) is not int):
                break
            thought = opened.get(ref['id'])
            if thought is None or thought.version != ref['version']:
                break
            pins.append((thought.id, thought.version))
        if len(pins) != 2 or pins[0][0] == pins[1][0]:
            continue
        left, right = sorted(pins)
        key = left[0], right[0]
        if key != own_pair:
            result[key] = Pair(*left, *right)
    return tuple(result.values())


class PairReviewQueue:
    def __init__(self, store, *, clock=time):
        self.store, self.clock = store, clock
        with self.store.transaction(write=True) as c:
            c.execute(SCHEMA)
            c.execute("""CREATE INDEX IF NOT EXISTS memory_thought_pair_review_waiting
                         ON memory_thought_pair_reviews(status,available_at)""")

    def enqueue(self, pairs, *, session_id=None):
        with self.store.transaction(write=True) as c:
            return sum(c.execute("""
                INSERT INTO memory_thought_pair_reviews(
                    id,left_id,right_id,left_version,right_version,status,available_at,session_id,added_at)
                VALUES(?,?,?,?,?,'pending',?,?,?)
                ON CONFLICT(left_id,right_id) DO UPDATE SET
                    left_version=excluded.left_version,right_version=excluded.right_version,
                    status='pending',attempts=0,available_at=excluded.available_at,outcome=NULL
                WHERE memory_thought_pair_reviews.status IN ('completed','failed')
                  AND (excluded.left_version > left_version OR excluded.right_version > right_version)
                  AND excluded.left_version >= left_version AND excluded.right_version >= right_version
                  AND coalesce(outcome,'') != 'merged'""", (
                    uuid4().hex, p.left_id, p.right_id, p.left_version, p.right_version,
                    self.clock(), session_id, datetime.fromtimestamp(self.clock(),timezone.utc).isoformat(timespec='microseconds'))).rowcount for p in pairs)

    def claim(self, *, lease_seconds=900, is_pausing=None, session_ids=None):
        with self.store.transaction(write=True) as c:
            if paused(c) or (is_pausing is not None and is_pausing()):
                return None
            now = self.clock()
            eligibility, params = pair_predicate(c, session_ids)
            c.execute("""UPDATE memory_thought_pair_reviews SET status='failed',outcome='worker_interrupted',
                         lease_token=NULL,lease_until=NULL WHERE status='running' AND lease_until<=? AND attempts>=?""",
                      (now, MAX_TRIES))
            row = c.execute("""SELECT * FROM memory_thought_pair_reviews
                               WHERE ((status='pending' AND available_at<=?)
                                  OR (status='running' AND lease_until<=?))
                               AND ("""+eligibility+") ORDER BY available_at,id LIMIT 1",
                            (now, now, *params)).fetchone()
            if row is None:
                return None
            token = uuid4().hex
            c.execute("""UPDATE memory_thought_pair_reviews SET status='running',
                         attempts=attempts+1,lease_token=?,lease_until=? WHERE id=?""",
                      (token, now+lease_seconds, row['id']))
            return dict(row, lease_token=token, attempts=row['attempts']+1)

    @contextmanager
    def owned(self, claim):
        with self.store.transaction(write=True) as c:
            row = c.execute("""SELECT * FROM memory_thought_pair_reviews
                               WHERE id=? AND status='running' AND lease_token=? AND lease_until>?""",
                            (claim['id'], claim['lease_token'], self.clock())).fetchone()
            if row is None:
                raise ThoughtConflict('duplicate review lease no longer owned')
            yield c

    def settle(self, claim, outcome, *, fresh_pins=None, retry=False):
        """Call in the merge transaction; stale heads trigger the same job ID."""
        with self.owned(claim) as c:
            pending = retry and claim['attempts'] < MAX_TRIES
            status = ('pending' if pending else 'failed') if retry else 'completed'
            left, right = fresh_pins or (claim['left_version'], claim['right_version'])
            c.execute("""UPDATE memory_thought_pair_reviews
                         SET status=?,outcome=?,left_version=?,right_version=?,available_at=?,
                             lease_token=NULL,lease_until=NULL WHERE id=?""", (
                             status, outcome, left, right,
                             self.clock()+min(2**claim['attempts'],16) if pending else self.clock(),
                             claim['id']))

def pair_predicate(db, session_ids):
    from .thought_processing_selection import FRESH_MAC_ONLY, OWNER_POLICY
    from .queue_processing_policy import explicit, predicate
    active = explicit(db)
    if session_ids is FRESH_MAC_ONLY:
        # A side task cannot itself establish fresh native source admission.
        return '0', []
    extra, values = predicate(active, session='session_id', added='added_at')
    if session_ids is None or session_ids is OWNER_POLICY:
        return extra, values
    if not session_ids:
        return '0', []
    return f'({extra}) AND session_id IN (SELECT value FROM json_each(?))', [*values,json.dumps(session_ids)]


def pair_deadline(db, session_ids):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_thought_pair_reviews'").fetchone():
        return None
    eligibility,params=pair_predicate(db,session_ids)
    value=db.execute("SELECT min(CASE WHEN status='running' THEN lease_until ELSE available_at END) "
                     "FROM memory_thought_pair_reviews WHERE status IN ('pending','running') AND ("+eligibility+")",
                     params).fetchone()[0]
    return None if value is None else datetime.fromtimestamp(value,timezone.utc).isoformat(timespec='microseconds')


def shared_primary_sources(archive, cards, *, budget=64):
    """Collect shared raw provenance from exact pins, never from the current head."""
    def leaves(card):
        pending, seen, events = list(card.bases), set(), set()
        for _ in range(budget):
            if not pending:
                return events
            ref = pending.pop()
            event = ref.get('event_id')
            if isinstance(event, str) and event:
                events.add(event)
                continue
            key = ref.get('thought_id'), ref.get('version')
            if not isinstance(key[0], str) or type(key[1]) is not int or key in seen:
                continue
            seen.add(key)
            pin = archive.get(*key)
            if pin is not None and (pin.id, pin.version) == key:
                pending.extend(pin.bases)
        return events if not pending else set()

    left, right = cards
    return sorted(leaves(left) & leaves(right))


def process_pair(engine, queue, claim, cycle_factory):
    from .capture_question_research import QuestionResearch
    from .model import ModelError
    from .event_time import different_days
    from .processing_merge import merge_confirmed_pair, same_admission
    from .thought_engine import ThoughtEngine
    from .thought_selection import ThoughtSelection

    arch=engine.thoughts
    ids=claim['left_id'],claim['right_id']
    want=claim['left_version'],claim['right_version']
    def heads():
        return tuple(arch.get(i) for i in ids)
    def exact(rows):
        return all(row and row.id==key for row,key in zip(rows,ids))
    def refresh_or_finish(rows):
        if not exact(rows):
            queue.settle(claim,'no_longer_distinct')
        else:
            queue.settle(claim,'version_conflict',fresh_pins=tuple(row.version for row in rows),retry=True)
        return {'pair_review_job_id':claim['id']}
    try:
        rows=heads()
        if not exact(rows) or tuple(row.version for row in rows)!=want:
            return refresh_or_finish(rows)
        if not same_admission(arch,*rows):
            queue.settle(claim,'different_admission')
            return {'pair_review_job_id':claim['id']}
        if different_days(*(row.metadata.get('event_time') for row in rows)):
            queue.settle(claim,'different')
            return {'pair_review_job_id':claim['id']}
        selection=ThoughtSelection(arch,thought_ids=ids,agent_bound=True,current_only=True,
                                   lexical_retrieval=engine.retrieval)
        selected=ThoughtEngine(selection,engine.model,engine.candidates,retrieval=engine.retrieval)
        search=QuestionResearch(selected,'Compare these two saved statements.')
        search.thought_ids.update(ids)
        packet=[search.read({'id':key,'action':'thought'}) for key in ids]
        if any(search.opened.get(key) != row for key,row in zip(ids,rows)):
            return refresh_or_finish(heads())
        shared_sources = shared_primary_sources(arch, rows)
        for row,item in zip(rows,packet):
            item['shared_primary_source_ids'] = shared_sources
            item['text']=row.text
            item['question']=row.question
        with cycle_factory() as cycle:
            verdict=cycle.compare_duplicate_pair(search,packet,own_pair=ids)
        if verdict not in ('same','different','ambiguous'):
            raise ModelError('invalid duplicate verdict')
        with queue.owned(claim):
            current=heads()
            if current!=rows:
                return refresh_or_finish(current)
            if verdict=='same':
                merge_confirmed_pair(arch,*rows)
            queue.settle(claim,'merged' if verdict=='same' else verdict)
    except ThoughtConflict:
        try:
            return refresh_or_finish(heads())
        except ThoughtConflict:
            return {'pair_review_job_id':claim['id']}
    except (ModelError, ValueError, OSError):
        try:
            queue.settle(claim,'review_failed',retry=True)
        except ThoughtConflict:
            pass
    return {'pair_review_job_id':claim['id']}
