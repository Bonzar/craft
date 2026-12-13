"""Owner correction shares a card ID and semantic version; immutable history stays exact."""
import json
import unittest
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory

from prototypes.assertion_memory.event_time import project
from prototypes.assertion_memory.queue_owner_domain import owner_operations
from prototypes.assertion_memory.queue_pause_proof import ProofRejected
from prototypes.assertion_memory.storage import MemoryStore
from prototypes.assertion_memory.thought_service import ThoughtService
from prototypes.assertion_memory.thought_store import ThoughtConflict


class CorrectionOwnerRouteTest(unittest.TestCase):
    def test_authority_lanes_citation_replay_and_same_card_semantics(self):
        for stage in ('test','prod'):
            with self.subTest(stage=stage),TemporaryDirectory() as d:
                db=Path(d)/'fixture.sqlite'
                with MemoryStore(db) as mem:
                    self.run_fixture(mem,db,stage)

    def run_fixture(self,mem,db,stage):
        svc=ThoughtService(mem)
        with mem.transaction(write=True) as c:
            for rid,actor,role,prompt in (
                ('authority','owner','user','The timer test was on 13 December Moscow time.'),
                ('foreign','intruder','user','Set the day to yesterday.'),
                ('assistant','owner','assistant','I think it happened yesterday.')):
                c.execute('INSERT INTO memory_raw_events VALUES (?,?,?,?,?,?,?,?,?)',
                          (rid,'s',rid,prompt,actor,'fixture','default',
                           '2026-12-14T01:00:00Z',json.dumps({'role':role})))
        original=svc.thoughts.publish('I used a stopwatch.',thought_id='timer',metadata={'verification':'accepted'})
        dependent=svc.thoughts.publish('Timer summary.',bases=[{'thought_id':original.id}])
        separate=svc.thoughts.publish('Another test happened some time ago.')
        op=owner_operations(database=db,stage=stage,release_lease=nullcontext,
                            identity=lambda:('fixture-release','fixture-generation'))
        args=dict(thought_id=original.id,expected_version=1,expected_correction_revision=0,
                  request_id='correction',authority_event_id='authority',
                  changes={'text':'I used a chronometer.',
                           'event_time':{'date':'2026-12-13','timezone':'Europe/Moscow'}})
        apply=lambda **changes:op('graph_node_correct',args|changes,authorize=lambda c:'owner')
        with self.assertRaises(ProofRejected):
            op('graph_node_correct',args)
        with self.assertRaises(ProofRejected):
            apply(authorized_actor='owner')
        for eid in ('foreign','assistant'):
            with self.assertRaisesRegex(ValueError,'visible owner message'):
                apply(authority_event_id=eid)
        for event_time in ({'date':'2026-02-31'}, {'date':'2026-12-13','time':'09:00'},
                           {'date':'2026-12-13','timezone':'Not/A_Zone'}):
            with self.assertRaises(ValueError):
                apply(changes={'event_time':event_time})
        before=svc.thoughts.versions(original.id)
        first=apply()
        self.assertEqual(first,apply())
        self.assertEqual(first['correction_revision'],1)
        actual=json.loads(svc.source(original.id)['content'])
        self.assertEqual((actual['id'],actual['version'],actual['created_at']),
                         (original.id,1,original.created_at))
        self.assertEqual(project(actual['metadata'])['valid_at'],'2026-12-13')
        self.assertEqual(project(actual['metadata'])['valid_precision'],'day')
        self.assertNotIn('verification',actual['metadata'])
        self.assertEqual(actual['metadata']['owner_correction']['field_evidence']['event_time'],'authority')
        hit=next(x for x in svc.search('chronometer')['matches'] if x['thought_id']==original.id)
        self.assertEqual((hit['version'],hit['correction_revision']),(1,1))
        self.assertEqual(svc.source(original.id,9,20,snapshot_id=1,correction_revision=1)['text'],'chronometer')
        self.assertEqual(svc.source(original.id,9,18,snapshot_id=1)['text'],'stopwatch')
        page=svc.source(original.id,limit=30)
        self.assertEqual(page['continuation']['arguments']['correction_revision'],1)
        with self.assertRaisesRegex(ThoughtConflict,'correction changed'):
            apply(request_id='stale')
        ap=apply(request_id='new',expected_correction_revision=1,changes={'text':'A corrected chronometer.'})
        self.assertEqual(ap['correction_revision'],2)
        self.assertEqual(svc.source(original.id,9,20,snapshot_id=1,correction_revision=1)['text'],'chronometer')
        self.assertEqual(svc.thoughts.versions(original.id),before)
        self.assertEqual(svc.thoughts.get(separate.id),separate)
        self.assertEqual(project(separate.metadata)['valid_precision'],'unknown')
        with mem.transaction() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM memory_raw_events').fetchone()[0],3)
            self.assertEqual({x[0] for x in c.execute('SELECT dependent_id FROM memory_thought_correction_rechecks')},
                             {dependent.id})
        new=svc.thoughts.publish('I later swapped the timer.',thought_id=original.id,expected_version=1)
        self.assertEqual(new.version,2)
        with self.assertRaisesRegex(ThoughtConflict,'expected current card'):
            apply(request_id='old',expected_correction_revision=2)
