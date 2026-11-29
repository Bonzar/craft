"""One normal sequential capture through an injected portable frozen provider."""
from contextlib import nullcontext
from pathlib import Path
import tempfile
import unittest

from ..frozen_single_source import FrozenSingleSource
from ..frozen_source_envelope import FrozenObjection, FrozenSourceEnvelope
from ..queue import CaptureQueue
from ..storage import MemoryStore
from ..thought_engine import ThoughtEngine
from ..thought_store import ThoughtStore
from ..thought_worker import ThoughtWorker


class FrozenOrdinary(unittest.TestCase):
    def test_one_worker_keeps_sibling_and_repair_uses_only_original_options(self):
        first='«Лист» подтвердил поставку картона во вторник, но цветная бумага приедет не раньше четверга.'
        second='Решили перенести обновление всей полки для творчества на четверг, а картон принять отдельно.'
        calls=[]
        outer=self
        class Cycle:
            def construct(self,snapshot):
                self.pin=snapshot
                calls.append('construct')
                import json
                material=json.loads(snapshot.payload)
                outer.assertEqual(len(material['slots']),1)
                records=next(iter(material['slots'].values()))
                outer.assertIn('Fictional earlier context.',snapshot.payload.decode())
                options={f['text'].strip():f['option'] for r in records for f in r.get('fragments',[]) }
                self.a,self.b=options[first],options[second]
                return self.drafts((first,self.a),('Wrong shelf date.',self.b))
            def drafts(self,*pairs):
                return {'thoughts':[{'text':text,'question':None,'support_fragments':[option]}
                                    for text,option in pairs],'needs_detail':None}
            def verify(self,snapshot,offered):
                outer.assertIs(snapshot,self.pin)
                calls.append(('verify',tuple(slot for slot,_ in offered)))
                return [FrozenObjection(slot,self.b,'scope_mismatch') for slot,row in offered
                        if slot==1 and row['text']!=second]
            def repair(self,digest,objections):
                outer.assertEqual(digest,self.pin.digest)
                outer.assertEqual(objections,(FrozenObjection(1,self.b,'scope_mismatch'),))
                calls.append('repair')
                return {1:self.drafts((second,self.b))}
        def no_model(_):
            self.fail('ordinary model may not execute while frozen cycle is admitted')
        with tempfile.TemporaryDirectory() as tmp, MemoryStore(Path(tmp)/'f.sqlite') as db:
            q=CaptureQueue(db); thoughts=ThoughtStore(db)
            with db.transaction(write=True) as connection: q._scheduler_schema(connection)
            prior=q.capture_event('fixture','earlier','Fictional earlier context.',source='fixture')
            raw=q.capture_event('fixture','current',first+' '+second,source='fixture')
            cycle=Cycle()
            work=ThoughtWorker(q,ThoughtEngine(thoughts,no_model),lane='source',
                source_extractor_factory=lambda engine:FrozenSingleSource(engine,lambda:nullcontext(cycle)))
            # Explicitly claim ordinary current source, leaving earlier record as context only.
            result=work._source(work._claim_source(event_id=raw.id))
            self.assertEqual(result.status,'completed',result.error)
            self.assertEqual(calls,['construct',('verify',(0,1)),'repair',('verify',(1,))])
            self.assertEqual({row.text for row in thoughts.list_thoughts()},{first,second})
            for row in thoughts.list_thoughts():
                self.assertEqual(row.version,1)
                self.assertTrue(any(b.get('event_id')==raw.id for b in row.bases))

    def test_real_application_gate_revokes_retained_callback_on_worker_handoff(self):
        import json
        from ..frozen_application_cycle import FrozenApplicationCycle

        text = 'The fictional bookshop opens Thursday.'
        repair_text = 'The fictional bookshop opens Friday.'
        seen = []
        dispatches = []
        sessions = []
        call = {'jsonrpc':'2.0','id':1,'method':'tools/call',
                'params':{'name':'frozen_capture','arguments':{}}}

        def body(text):
            return {'thoughts':[{'text':text,'question':None,'support_fragments':[0]}],
                    'needs_detail':None}

        class Generator:
            def turn(inner, request, *, tools, dispatch):
                seen.append((request['operation'], inner))
                if request['operation'] == 'construct':
                    self.assertEqual([tool['name'] for tool in tools], ['frozen_capture'])
                    self.assertEqual(json.loads(dispatch(call)['result']['content'][0]['text']), request['snapshot'])
                    dispatches.append(dispatch)
                    return body(repair_text)
                self.assertEqual(request['operation'], 'repair')
                self.assertEqual(tools, ())
                self.assertIn('error', dispatch(call))
                self.assertEqual(set(request), {'operation','snapshot_sha256','objections'})
                return {'0': body(text)}

        class Reviewer:
            def turn(inner, request, *, tools, dispatch):
                seen.append((request['operation'], inner))
                self.assertEqual(tools, ())
                self.assertIn('error', dispatches[0](call))
                self.assertIn('error', dispatch(call))
                self.assertEqual(request['snapshot_sha256'], inner.digest)
                draft = request['offered'][0][1]['text']
                return ({'accepted':[0],'objections':[]} if draft == text else
                        {'accepted':[],'objections':[{'slot':0,'option':0,'reason':'scope_mismatch'}]})

        def open_review():
            reviewer = Reviewer()
            reviewer.digest = digests[0]
            sessions.append(reviewer)
            return nullcontext(reviewer)

        digests = []
        class GeneratorWithPin(Generator):
            def turn(inner, request, **kw):
                if request['operation'] == 'construct':
                    digests.append(request['snapshot_sha256'])
                return super().turn(request, **kw)
        generator = GeneratorWithPin()
        with tempfile.TemporaryDirectory() as tmp, MemoryStore(Path(tmp)/'f.sqlite') as db:
            q=CaptureQueue(db); store=ThoughtStore(db)
            with db.transaction(write=True) as connection: q._scheduler_schema(connection)
            q.capture_event('session','turn',text,source='fixture')
            worker=ThoughtWorker(q, ThoughtEngine(store,lambda _:self.fail('legacy model called')),lane='source',
                source_extractor_factory=lambda e:FrozenSingleSource(e,lambda:FrozenApplicationCycle(
                    lambda:nullcontext(generator),open_review)))
            result=worker.run_once()
            self.assertEqual(result.status,'completed',result.error)
            self.assertEqual(seen,[('construct',generator),('verify',sessions[0]),
                                   ('repair',generator),('verify',sessions[1])])
            self.assertIsNot(sessions[0],sessions[1])
            self.assertEqual([thought.text for thought in store.list_thoughts()],[text])

    def test_residual_three_repairs_then_checkpoint_without_new_cycle(self):
        text='The fictional shelf opens Thursday.'
        calls=[]
        class Cycle:
            def construct(self, envelope):
                self.snapshot=envelope
                calls.append('construct')
                return self.body()
            def body(self):
                return {'thoughts':[{'text':text,'question':None,'support_fragments':[0]}],
                        'needs_detail':None}
            def verify(self, envelope, offered):
                assert envelope is self.snapshot
                return [FrozenObjection(0,0,'missing_meaning')]
            def repair(self, digest, objections):
                assert digest==self.snapshot.digest and len(objections)==1
                calls.append('repair')
                return {0:self.body()}
        with tempfile.TemporaryDirectory() as tmp, MemoryStore(Path(tmp)/'f.sqlite') as db:
            q=CaptureQueue(db); thoughts=ThoughtStore(db)
            raw=q.capture_event('fixture','current',text,source='fixture')
            cycle=Cycle()
            work=ThoughtWorker(q,ThoughtEngine(thoughts,lambda _: self.fail('unexpected lookup')),lane='source',
                source_extractor_factory=lambda engine:FrozenSingleSource(engine,lambda:nullcontext(cycle)))
            result=work.run_once()
            self.assertEqual((result.status,result.phase),('pending','partial_source'))
            self.assertEqual(calls,['construct','repair','repair','repair'])
            self.assertFalse(thoughts.list_thoughts())
            q.retry(raw.id)
            retry=work.run_once()
            self.assertIn('checkpoint requires explicit recovery',retry.error)
            self.assertEqual(calls,['construct','repair','repair','repair'])

    def test_one_and_many_share_frozen_envelope_and_differ_by_scope(self):
        a={'records':['original']}
        one=FrozenSourceEnvelope.bind('a',[('first',a)])
        many=FrozenSourceEnvelope.bind('a',[('first',a),('second',{})])
        other=FrozenSourceEnvelope.bind('b',[('first',a)])
        a['records'].clear()
        self.assertIn(b'original',one.payload)
        self.assertEqual(len({one.digest,many.digest,other.digest}),3)

    def test_provider_unknown_or_interrupted_never_reconstructs_after_restart(self):
        import json
        from datetime import datetime, timedelta, timezone
        class Interrupted(BaseException):
            pass
        for signal in (RuntimeError, Interrupted):
            with self.subTest(signal=signal.__name__), tempfile.TemporaryDirectory() as tmp:
                path=Path(tmp)/'fixture.sqlite'
                clock=[datetime(2026,11,29,tzinfo=timezone.utc)]
                calls=[]
                class Cycle:
                    def construct(self, envelope):
                        calls.append(envelope.digest)
                        raise signal('fixture ended without a confirmed outcome')
                def no_model(_):
                    self.fail('default fallback must not call generation')
                with MemoryStore(path) as db:
                    q=CaptureQueue(db,clock=lambda:clock[0],lease_seconds=30)
                    raw=q.capture_event('fixture','current','Original frozen text.',source='fixture')
                    worker=ThoughtWorker(q,ThoughtEngine(ThoughtStore(db),no_model),lane='source',
                        source_extractor_factory=lambda e:FrozenSingleSource(e,lambda:nullcontext(Cycle())))
                    if signal is Interrupted:
                        with self.assertRaises(Interrupted):
                            worker.run_once()
                    else:
                        self.assertEqual(worker.run_once().status,'pending')
                    self.assertEqual(q.get(raw.id).phase,'partial_source')
                clock[0]+=timedelta(seconds=60)
                with MemoryStore(path) as db:
                    q=CaptureQueue(db,clock=lambda:clock[0],lease_seconds=30)
                    other=q.capture_event('fixture','other','Different candidate context.',source='fixture')
                    thoughts=ThoughtStore(db)
                    class Restarted(ThoughtWorker):
                        def _context(self,event):
                            self.selected_unfrozen_context=True
                            return [other]
                    restarted=Restarted(q,ThoughtEngine(thoughts,no_model),lane='source')
                    settled=restarted._source(restarted._claim_source(event_id=raw.id))
                    self.assertFalse(hasattr(restarted,'selected_unfrozen_context'))
                    self.assertIn('frozen source checkpoint requires explicit recovery',settled.error)
                    self.assertFalse(thoughts.list_thoughts())
                    with db.transaction() as c:
                        saved=c.execute('SELECT progress FROM memory_source_draft_checkpoints WHERE job_id=?',(raw.id,)).fetchone()
                    self.assertEqual([json.loads(saved[0])['frozen_dispatch']],calls)

    def test_repeated_event_in_other_scope_cannot_revise_accepted_thought(self):
        text='The fictional school shelf is open.'
        observed=[]
        class Cycle:
            def construct(self, envelope):
                observed.append(envelope.digest)
                return {'thoughts':[{'text':text,'question':None,'support_fragments':[0]}],
                        'needs_detail':None}
            def verify(self,envelope,offered):
                return []
        def no_model(_):
            self.fail('baseline provider must not be called')
        with tempfile.TemporaryDirectory() as tmp, MemoryStore(Path(tmp)/'f.sqlite') as db:
            q=CaptureQueue(db); store=ThoughtStore(db)
            with db.transaction(write=True) as connection: q._scheduler_schema(connection)
            source=q.capture_event('one-session','one-turn',text,source='fixture',scope='one-scope')
            worker=ThoughtWorker(q,ThoughtEngine(store,no_model),lane='source',
                source_extractor_factory=lambda engine:FrozenSingleSource(engine,lambda:nullcontext(Cycle())))
            accepted=worker.run_once()
            self.assertEqual(accepted.status,'completed',accepted.error)
            kept,=store.list_thoughts()
            with self.assertRaisesRegex(ValueError,'already has different provenance'):
                q.capture_event('one-session','one-turn',text,source='fixture',scope='another-scope')
            self.assertIsNone(worker.run_once())
            self.assertEqual(store.list_thoughts(),[kept])
            self.assertEqual((kept.version,len(observed)),(1,1))
            self.assertEqual(q.get_event(source.id).scope,'one-scope')

    def test_input7_independently_accepts_sibling_then_repairs_exact_remaining_fact(self):
        import json
        delivery='«Лист» подтвердил поставку картона во вторник, но цветная бумага приедет не раньше четверга.'
        shelf='Решили перенести обновление всей полки для творчества на четверг, а картон принять отдельно.'
        repairs=[]; reviews=[]
        class Cycle:
            def construct(self,snapshot):
                self.snapshot=snapshot
                records=next(iter(json.loads(snapshot.payload)['slots'].values()))
                opts={f['text'].strip():f['option'] for r in records for f in r.get('fragments',[])}
                self.a,self.b=opts[delivery],opts[shelf]
                return self.body(('All supplies arrive Tuesday.',self.a),('Update the shelf Tuesday.',self.b))
            def body(self,*entries):
                return {'thoughts':[{'text':fact,'question':None,'support_fragments':[option]}
                                    for fact,option in entries],'needs_detail':None}
            def verify(self,snapshot,offered):
                self_case.assertEqual(snapshot,self.snapshot)
                reviews.append(tuple(i for i,_ in offered))
                expected={0:delivery,1:shelf}
                return [FrozenObjection(i,[self.a,self.b][i],['scope_mismatch','missing_meaning'][i])
                        for i,row in offered if row['text']!=expected[i]]
            def repair(self,digest,objections):
                self_case.assertEqual(digest,self.snapshot.digest)
                repairs.append(tuple(ref.slot for ref in objections))
                if len(repairs)==1:
                    return {0:self.body((delivery,self.a)),1:self.body(('The shelf update follows the early delivery.',self.b))}
                if len(repairs)==2:
                    return {1:self.body(('Update the shelf Thursday; accept all deliveries then.',self.b))}
                return {1:self.body((shelf,self.b))}
        self_case=self
        with tempfile.TemporaryDirectory() as tmp, MemoryStore(Path(tmp)/'f.sqlite') as db:
            q=CaptureQueue(db); store=ThoughtStore(db)
            with db.transaction(write=True) as c: q._scheduler_schema(c)
            raw=q.capture_event('kompus-sequential','kompus-sequential-06',delivery+' '+shelf,
                                source='fixture',scope='kompus-sequential')
            worker=ThoughtWorker(q,ThoughtEngine(store,lambda _: self.fail('fallback generation invoked')),
                lane='source',source_extractor_factory=lambda e:FrozenSingleSource(e,lambda:nullcontext(Cycle())))
            result=worker.run_once()
            self.assertEqual((result.status,result.phase),('completed','done'),result.error)
            self.assertEqual(reviews,[(0,1),(0,1),(1,),(1,)])
            self.assertEqual(repairs,[(0,1),(1,),(1,)])
            rows=store.list_thoughts()
            self.assertEqual(sorted(row.text for row in rows),sorted([delivery,shelf]))
            self.assertTrue(all(row.version==1 and any(b.get('event_id')==raw.id for b in row.bases)
                                for row in rows))
            with db.transaction() as c:
                self.assertIsNone(c.execute('SELECT 1 FROM memory_source_draft_checkpoints WHERE job_id=?',
                                            (raw.id,)).fetchone())
