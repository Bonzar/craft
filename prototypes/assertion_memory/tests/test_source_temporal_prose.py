"""Controlled source/answer transport regression; not a live semantic grade."""
from contextlib import nullcontext
from types import SimpleNamespace
import unittest

from ..event_time import bind
from ..frozen_application_cycle import FrozenApplicationCycle
from ..frozen_source_envelope import FrozenSourceEnvelope
from .test_frozen_answer_scope import coverage

RULE_TEXT = 'make the bound calendar date explicit once in the thought text'


class SourceTemporalProse(unittest.TestCase):
    def test_reusable_specific_fact_has_durable_date_not_relative_to_reader(self):
        question = 'When did the inspection record the second reading?'
        occurrences = (
            ('2026-04-12T23:55:00Z', 'Europe/Paris', 'Today the inspection recorded the second reading.'),
            ('2026-04-13T23:55:00Z', 'Europe/Paris', 'Today another inspection recorded its reading.'),
            ('2026-04-15T13:00:00Z', None, 'Today the inspection recorded an unsigned reading.'),
        )
        records = [
            {'role':'source', 'text': text, 'origin':{'source_message_at': stamp, 'timezone': zone},
             'fragments':[{'option': i, 'text': text}]}
            for i, (stamp, zone, text) in enumerate(occurrences)
        ]
        catalog = SimpleNamespace(records=records, fragments=[
            SimpleNamespace(option=i, record_index=i) for i in range(len(records))])
        source = FrozenSourceEnvelope.bind('fixture', [('turn', records)])
        ask = FrozenSourceEnvelope.bind('fixture', [('capture-question',
            [{'role': 'question', 'text': question}, *records])])
        known = [{'basis_option': i, 'anchor':'utterance-day', 'local_date':None,
                  'local_time':None, 'timezone': None, 'part_of_day':None} for i in range(len(records))]
        dates = [bind(proposal, [i], catalog) for i, proposal in enumerate(known)]
        self.assertEqual([d['date'] if d else None for d in dates], ['2026-04-13','2026-04-14',None])
        self.assertTrue(all(d['time'] is None and d['timezone']=='Europe/Paris' for d in dates if d))
        source_requests, review_requests = [], []

        def generator(request, *, tools, dispatch):
            source_requests.append(request)
            if request['operation'] != 'construct':
                return {'thoughts': [], 'needs_detail': None}
            durable = RULE_TEXT in request['instruction']
            return {'needs_detail':None, 'thoughts':[
                {'text': rec['text'].replace('Today', f"On {day['date']}", 1) if durable and day else rec['text'],
                 'event_time': known[i], 'support_fragments': [i], 'question': None}
                for i, (rec, day) in enumerate(zip(records, dates))]}

        def reviewer(request, *, tools, dispatch):
            review_requests.append(request)
            if request['operation'] == 'verify':
                return {'accepted': [0,1,2], 'objections': [], 'source_claims': [
                    {'slot':i,'claims':[dict(output_quote=d['text'],primary_option=i,
                        primary_quote=records[i]['text'],context_options=[])]} for i,d in request['offered']
                ]}
            offered = request['target']
            same_event = offered.get('event_time') == dates[0]
            contains_deliverable_value = dates[0]['date'] in offered['text']
            same = same_event and contains_deliverable_value
            return {'verdict':'same' if same else 'different', 'answer_coverage':[
                coverage('supported', 'When', dates[0]['date'], 0, records[0]['text'])
            ] if same else []}

        factory = lambda fn: lambda: nullcontext(SimpleNamespace(turn=fn))
        with FrozenApplicationCycle(factory(generator), factory(reviewer)) as cycle:
            body=cycle.construct(source)
            cycle.verify(source, list(enumerate(body['thoughts'])),
                         allow_non_durable=True, event_time_checks=[dict(slot=i, effective=d) for i,d in enumerate(dates)])
        search = SimpleNamespace(question=question, envelope=lambda:ask, seal=lambda:None,
                                 dispatch=lambda _: {'result': {'tools': []}})
        with FrozenApplicationCycle(factory(generator), factory(reviewer)) as cycle:
            cycle.research(search)
            outcomes = [cycle.verify_target(ask, question, dict(id=f'thought-{i}',version=1,
                         text=item['text'],question=None,event_time=dates[i]), {}, reuse=True)
                        for i,item in enumerate(body['thoughts'])]
        self.assertEqual(outcomes, ['same','different','different'])
        self.assertEqual(review_requests[1]['target']['event_time'], dates[0])
        self.assertEqual(review_requests[2]['target']['event_time'], dates[1])
        self.assertIsNone(review_requests[3]['target']['event_time'])
        self.assertIn(RULE_TEXT, source_requests[0]['instruction'])
        self.assertIn(RULE_TEXT, review_requests[0]['instruction'])
        self.assertNotIn(RULE_TEXT, review_requests[1]['instruction'])
        self.assertEqual(review_requests[0]['code_validation']['event_times'][2]['effective'], None)
        self.assertEqual(body['thoughts'][2]['text'], records[2]['text'])
        self.assertEqual(occurrences[0][2], records[0]['text'])
        self.assertEqual(review_requests[1]['snapshot']['slots']['capture-question'][1]['text'],
                         occurrences[0][2])
        self.assertEqual(len(review_requests),4)

    def test_persisted_source_proof_keeps_raw_text_zone_and_supported_granularity(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from ..event_time import project
        from ..frozen_single_source import FrozenSingleSource
        from ..queue import CaptureQueue
        from ..storage import MemoryStore
        from ..thought_engine import ThoughtEngine
        from ..thought_store import ThoughtStore
        from ..thought_support import prepare_support

        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        store = MemoryStore(Path(scratch.name) / 'source-time.sqlite')
        self.addCleanup(store.close)
        queue = CaptureQueue(store)
        thoughts = ThoughtStore(store)
        engine = ThoughtEngine(thoughts, None)
        fixtures = (
            ('The day before yesterday in the evening the office opened.',
             'The office opened on 2026-04-13 in the evening.', 'stated', '2026-04-13', None,
             'evening', 'day', '2026-04-13'),
            ('Today the office opened at 08:10 and mentioned an earlier undated opening.',
             'The office opened on 2026-04-15 at 08:10 and mentioned an earlier undated opening.',
             'utterance-day', None, '08:10', None, 'minute', '2026-04-15T08:10:00+02:00'),
            ('The inspection normally opens in the evening.',
             'The inspection normally opens in the evening.', None, None, None, None, 'unknown', None),
        )
        for i, (prompt, text, anchor, date, clock, period, precision, projected) in enumerate(fixtures):
            with self.subTest(precision=precision):
                uri=f'fixture://source-time/{i}'
                raw=queue.capture_event('source-time', f'source-{i}', prompt, source=uri, scope='fixture',
                    actor='fixture-speaker', metadata={'role':'user','timezone':'Europe/Paris',
                        'source_message_at':'2026-04-14T23:15:00Z',
                        'source_message_clock_basis':{'kind':'producer','field':'sent_at',
                            'value':'2026-04-14T23:15:00Z','source':uri}},
                    recorded_at='2026-04-18T19:00:00Z')
                _, _, origin, records, bases=engine._source_packet(raw)
                catalog=prepare_support(records,bases)
                envelope=FrozenSourceEnvelope.bind('fixture', [('raw', catalog.wire)])
                proposed = None if anchor is None else dict(basis_option=0, anchor=anchor, local_date=date,
                    local_time=clock, timezone=None, part_of_day=period)
                draft={'text':text,'question':None,'support_fragments':[0],'event_time':proposed}
                def generate(request, *, tools, dispatch):
                    if precision=='day' and 'Use utterance-day only for the utterance’s own local day' not in request['instruction']:
                        # Same controlled generator exposes the previously ambiguous anchor choice.
                        wrong=dict(proposed,anchor='utterance-day',local_date=None)
                        return {'thoughts':[dict(draft,event_time=wrong)], 'needs_detail':None}
                    return {'thoughts':[draft], 'needs_detail':None}
                def verify(request, *, tools, dispatch):
                    if request['operation']=='source_coverage':
                        return {'omissions':[]}
                    self.assertIn(RULE_TEXT, request['instruction'])
                    return {'accepted':[0], 'objections':[], 'source_claims': [
                        dict(slot=0,claims=[dict(output_quote=text,primary_option=0,
                            primary_quote=catalog.fragments[0].text,context_options=[])])]}
                with FrozenApplicationCycle(lambda:nullcontext(SimpleNamespace(turn=generate)),
                                            lambda:nullcontext(SimpleNamespace(turn=verify))) as cycle:
                    body=cycle.construct(envelope)
                    approved=FrozenSingleSource(engine,None).review(cycle,envelope,catalog,body,allow_non_durable=True)
                saved,=engine.publish_source_drafts(raw,approved)
                live=thoughts.get(saved.id,saved.version)
                audited=queue.get_event(raw.id)
                self.assertEqual(audited.prompt,prompt)
                self.assertEqual(live.text,text)
                self.assertEqual(live.origin['actor'],'fixture-speaker')
                self.assertEqual(live.origin['source'],uri)
                self.assertEqual(live.origin['event_id'],raw.id)
                self.assertTrue(all(b['event_id']==raw.id for b in live.bases))
                self.assertEqual(project(live.metadata)['valid_precision'],precision)
                self.assertEqual(project(live.metadata)['valid_at'],projected)
                if precision=='day':
                    self.assertIsNone(live.metadata['event_time']['time'])
                    self.assertEqual(live.metadata['event_time']['part_of_day'],'evening')

    def test_resolving_a_source_reference_does_not_copy_prior_standalone_fact(self):
        records=[
            {'role':'source','text':'The new review took place in the same room.',
             'fragments':[{'option':0,'text':'The new review took place in the same room.'}]},
            {'role':'context','text':'The prior planning meeting was in room Delta.',
             'fragments':[{'option':1,'text':'The prior planning meeting was in room Delta.'}]},
        ]
        frozen=FrozenSourceEnvelope.bind('fixture',[('turn',records)])
        raw_only=records[0]['text']
        prior=records[1]['text']
        expected='The new review took place in room Delta.'
        seam='Do not repeat an older independent assertion'
        saw=[]

        def generate(request,*,tools,dispatch):
            text=expected if seam in request['instruction'] else expected+' '+prior
            return {'thoughts':[{'text':text,'question':None,'support_fragments':[0,1]}], 'needs_detail':None}

        def review(request,*,tools,dispatch):
            saw.append(request)
            return {'accepted':[0],'objections':[], 'source_claims': [
                dict(slot=0,claims=[dict(output_quote=expected,primary_option=0,
                                         primary_quote=raw_only,context_options=[1])])]}

        with FrozenApplicationCycle(lambda:nullcontext(SimpleNamespace(turn=generate)),
                                    lambda:nullcontext(SimpleNamespace(turn=review))) as cycle:
            result=cycle.construct(frozen)
            cycle.verify(frozen,list(enumerate(result['thoughts'])),allow_non_durable=True)
        self.assertEqual(result['thoughts'][0]['text'],expected)
        self.assertEqual(result['thoughts'][0]['support_fragments'],[0,1])
        self.assertIn(seam,saw[0]['instruction'])
        self.assertIn('only when the new primary source itself makes that comparison',saw[0]['instruction'])
        self.assertEqual(saw[0]['snapshot']['slots']['turn'][0]['text'],raw_only)
        self.assertEqual(saw[0]['snapshot']['slots']['turn'][1]['text'],prior)
