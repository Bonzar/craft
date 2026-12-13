import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from prototypes.assertion_memory import capture_batch, dialogue, event_time
from prototypes.assertion_memory.mcp_server import ServiceConfig
from prototypes.assertion_memory.native_assertion_check import ClosedCatalog, _checked_origin_witness
from prototypes.assertion_memory.source_context import validate
from prototypes.assertion_memory.storage import MemoryStore
from prototypes.assertion_memory.thought_support import prepare_support

CLOCK = {'local_date':'2023-01-20','local_time':'16:04','timezone':None}
CONTEXT = {'session_start':CLOCK, 'image_caption':'A red door.\nA white sign.'}
BODY = 'Yesterday I fixed the handle.  It was loose.\n'


class SourceContextTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        db = str(Path(directory)/'source.sqlite')
        self.store = self.enterContext(MemoryStore(db))
        self.service = ServiceConfig(db=db,provider='none').service(self.store)
        self.stream = self.service.ingest_register('fixture-producer', 'fixture-session')
        self.row = {'session_id':'fixture-session','message_id':'m1','actor_id':'speaker',
                    'role':'user','position':0,'text':BODY,'source':'fixture://m1'}

    def batch(self, *rows):
        messages = [row | {'delivery':{k:self.stream[k] for k in ('stream_id','epoch')}|{'seq':seq}}
                    for seq,row in enumerate(rows,1)]
        with capture_batch.authorized_machine_batch():
            return capture_batch.capture(self.service, 'b'*64, messages)

    def test_batch_immutable_raw_text_and_context_projection(self):
        row = self.row | {'source_context':CONTEXT}
        receipt, = self.batch(row)['receipts']
        key = receipt['event']['id']
        self.assertEqual(self.batch(row)['receipts'][0]['event']['id'],key)
        self.assertEqual(receipt['event']['metadata']['source_context'],CONTEXT)
        for changed in ({'session_start':CLOCK}, CONTEXT|{'image_caption':'Different'}):
            with self.assertRaisesRegex(ValueError,'immutable'):
                self.batch(row|{'source_context':changed})
        raw = self.service.queue.get_event(key)
        self.assertEqual(raw.prompt,BODY)
        self.assertEqual(self.service.source(key,0,len(BODY))['span']['text'],BODY)
        ordinary = dialogue._event_record(raw,is_target=True)
        self.assertEqual((ordinary['text'],ordinary['source_context']),(BODY,CONTEXT))
        _,_,_,records,bases = self.service.engine._source_packet(raw)
        support = prepare_support(records,bases)
        wire = support.wire[0]
        self.assertEqual(wire['origin']['source_context'],CONTEXT)
        self.assertEqual(''.join(f['text'] for f in wire['fragments']),BODY)
        self.assertTrue(all(CONTEXT['image_caption'] not in f.text for f in support.fragments))
        self.assertIsNone(wire['origin']['source_message_at'])
        self.assertIsNone(wire['origin']['timezone'])
        self.assertIsNone(event_time.bind({'basis_option':0,'anchor':'utterance-day','local_date':None,
            'local_time':None,'timezone':None,'part_of_day':None},[0],support))
        self.assertIsNone(event_time.bind(None,[0],support))
        with self.store.transaction() as db:
            self.assertEqual(db.execute('select count(*) from memory_raw_events').fetchone()[0],1)

    def test_individual_replay_does_not_add_remove_or_replace_context(self):
        first = self.service.capture_message(**self.row,source_context=CONTEXT)
        self.assertEqual(first['event']['id'],
                         self.service.capture_message(**self.row,source_context=CONTEXT)['event']['id'])
        for context in (None, CONTEXT|{'session_start':CLOCK|{'timezone':'UTC'}}):
            with self.assertRaisesRegex(ValueError,'immutable source context'):
                self.service.capture_message(**self.row,source_context=context)
        other = self.row|{'message_id':'m2','position':1}
        self.service.capture_message(**other)
        with self.assertRaisesRegex(ValueError,'immutable source context'):
            self.service.capture_message(**other,source_context=CONTEXT)

    def test_invalid_second_member_is_atomic(self):
        row = self.row | {'source_context':CONTEXT}
        for invalid in ({'session_start':CLOCK|{'local_date':'2023-02-29'}},
                        {'session_start':CLOCK|{'local_time':'16:04Z'}},
                        {'session_start':CLOCK|{'timezone':'+03:00'}},
                        {'session_start':CLOCK|{'timezone':False}},
                        {'image_caption':'\x00not a caption'}, {'timezone':'UTC'}, {}, None):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.batch(row,row|{'message_id':'m2','position':1,'source_context':invalid})
        with self.store.transaction() as db:
            self.assertEqual(db.execute('select count(*) from memory_raw_events').fetchone()[0],0)

    def test_reviewer_receives_annotations_not_in_selected_raw_quote(self):
        stamp = _checked_origin_witness('speaker','fixture://m1',{'source_context':CONTEXT})
        self.assertNotEqual(stamp['witness'],_checked_origin_witness('speaker','fixture://m1',{})['witness'])
        catalog = ClosedCatalog([],[(0,'event',BODY,0,len(BODY))],exact_read_snapshot='a'*64,
                                source_origins={'event':stamp['visible']})
        proposal = catalog.project({'action':'new','candidate':None,'causes':[0]})
        self.assertEqual(proposal['source_origins']['event']['source_context'],CONTEXT)
        self.assertEqual(proposal['causes'][0]['text'],BODY)
        self.assertTrue(proposal['mechanical']['ready_to_write'])
        self.assertEqual(validate(CONTEXT),CONTEXT)
