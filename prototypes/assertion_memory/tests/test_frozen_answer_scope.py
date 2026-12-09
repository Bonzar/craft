"""Offline transport contract; semantic acceptance is in run_capture_quality_live."""
from contextlib import nullcontext
from types import SimpleNamespace
import unittest

from ..frozen_application_cycle import FrozenApplicationCycle
from ..frozen_single_source import FrozenSingleSource
from ..frozen_source_envelope import FrozenObjection, FrozenSourceEnvelope
from ..model import ModelError, SemanticUnavailable


def coverage(mode, request, answer, option, source):
    role = 'referent_anchor' if mode == 'explicit_gap' else 'requested_value'
    return {'mode': mode, 'request_quote': request, 'answer_quote': answer,
            'basis_options': [option], 'evidence_role': role,
            'source_option': option, 'source_quote': source}


class FrozenAnswerScope(unittest.TestCase):
    def test_question_and_answer_scope_reach_existing_native_roles_only(self):
        question = 'What is the missing serial number?'
        envelope = FrozenSourceEnvelope.bind('fixture', [('capture-question', [
            {'role': 'question', 'text': question},
            {'role': 'source', 'fragments': [{'option': 0, 'text': 'The verified record identifies the item.'}]},
        ])])
        draft = {'thoughts': [{'text': 'The supplied evidence does not state the serial number.',
                               'question': None, 'support_fragments': [0]}], 'needs_detail': None}
        generated, checked = [], []

        def generator(request, *, tools, dispatch):
            generated.append(request)
            return draft

        def reviewer(request, *, tools, dispatch):
            self.assertEqual(tools, ())
            checked.append(request)
            receipt = [coverage('explicit_gap', 'serial number', draft['thoughts'][0]['text'],
                                0, 'The verified record identifies the item.')]
            return {'accepted': [0], 'objections': [],
                    **({'answer_coverage': receipt} if request.get('requires_answer_coverage') else {})}

        search = SimpleNamespace(question=question, envelope=lambda: envelope, seal=lambda: None,
                                 dispatch=lambda _: {'result': {'tools': []}})
        with FrozenApplicationCycle(lambda: nullcontext(SimpleNamespace(turn=generator)),
                                    lambda: nullcontext(SimpleNamespace(turn=reviewer))) as cycle:
            cycle.research(search)
            cycle.complete_from_frozen(envelope, question)
            cycle.verify(envelope, [(0, draft['thoughts'][0])], question=question)
            cycle.verify(envelope, [(0, draft['thoughts'][0])])
        for request in [*generated, checked[0]]:
            self.assertEqual(request['question'], question)
            self.assertIn('Include every supported requested facet', request['instruction'])
            self.assertIn('can include a grounded relation or event and its supported timing', request['instruction'])
            self.assertIn('do not generalize a single occurrence', request['instruction'])
            self.assertIn('even when it is the only requested facet', request['instruction'])
            self.assertIn('not as proof of the missing value', request['instruction'])
            self.assertIn('No responsive evidence is the outcome only when neither', request['instruction'])
            self.assertIn('sufficient grounded detail', request['instruction'])
            self.assertIn('the level of detail it calls for', request['instruction'])
            self.assertIn('relevant time and state qualifications', request['instruction'])
            self.assertNotIn('For a general identity question', request['instruction'])
            self.assertNotIn('supported roles, background', request['instruction'])
            self.assertNotIn('material identity detail', request['instruction'])
        self.assertNotIn('question', checked[1])
        self.assertNotIn('No responsive evidence is the outcome', checked[1]['instruction'])
        self.assertIn('no_requested_evidence only when', checked[0]['instruction'])
        self.assertNotIn('no_requested_evidence', checked[1]['instruction'])
        self.assertIn('scope_mismatch for adjacent details', checked[0]['instruction'])
        self.assertIn('independently of factual support', checked[0]['instruction'])
        self.assertIn('first record marked question', checked[0]['instruction'])
        self.assertIn('must not change which information is requested', checked[0]['instruction'])
        self.assertNotIn('independently of factual support', checked[1]['instruction'])
        self.assertEqual(checked[0]['snapshot'], checked[1]['snapshot'])
        self.assertEqual(checked[0]['snapshot_sha256'], checked[1]['snapshot_sha256'])
        self.assertEqual(len(checked), 2)


    def test_followup_retains_generic_timing_and_referent_rules(self):
        text = 'Use the first state until the stated milestone.'
        questions = [{'slot': 0, 'questions': [{'question': 'When is the milestone expected?',
                                                'basis': 'the stated milestone'}]}]
        seen = []

        def generate(request, *, tools, dispatch):
            seen.append(request)
            return {'groups': questions}

        def review(request, *, tools, dispatch):
            seen.append(request)
            return {'edits': []}

        with FrozenApplicationCycle(lambda: nullcontext(SimpleNamespace(turn=generate)),
                                    lambda: nullcontext(SimpleNamespace(turn=review))) as cycle:
            self.assertEqual(cycle.followup_questions([text]), questions)
        for request in seen:
            self.assertIn('ask about that timing separately', request['instruction'])
            self.assertIn('does not establish timing or certainty', request['instruction'])
            self.assertNotIn('decision, restriction, or reserve', request['instruction'])
        self.assertIn('standalone question asking what', seen[1]['instruction'])

    def test_overview_unknown_request_keeps_contract_without_a_seed_example(self):
        from ..overview_review import _UNKNOWN_RULES

        self.assertIn('exact unknown clause from the answer', _UNKNOWN_RULES)
        self.assertIn('stable gap_id', _UNKNOWN_RULES)
        self.assertIn('basis=lookup_required', _UNKNOWN_RULES)
        self.assertIn('query/limit or source_ids', _UNKNOWN_RULES)
        self.assertNotIn('approval-date', _UNKNOWN_RULES)
        self.assertNotIn('approval date and issuer', _UNKNOWN_RULES)


    def test_terminal_no_evidence_is_bound_to_answer_slot_and_offered_support(self):
        records = [{'role': 'source', 'text': 'The account mentions a second label.'},
                   {'role': 'context', 'text': 'Unrelated background.'}]
        envelope = FrozenSourceEnvelope.bind('fixture', [('turn', records)])
        catalog = SimpleNamespace(records=records, bases=[{} for _ in records], fragments=[
            SimpleNamespace(option=i, record_index=i) for i in range(len(records))])
        draft = {'text': 'It is mentioned in the account.', 'question': None,
                 'support_fragments': [0]}
        body = {'thoughts': [draft], 'needs_detail': None}
        checks = []
        engine = SimpleNamespace(_emit=lambda *a, **kw: checks.append(a[0]),
                                 _bind_constructed_drafts=lambda *a, **kw: self.fail('must not bind a card'))
        for question, answer_scope, option, hint, error in (
            ('What is the second label?', True, 0, 'Cited material only mentions it.', SemanticUnavailable),
            ('What is the second label?', True, 1, 'Cited material only mentions it.', ModelError),
            ('What is the second label?', True, 0, None, ModelError),
            ('What is the second label?', False, 0, 'Refresh must not discard the card.', ModelError),
            (None, False, 0, 'Extraction cannot use an answer verdict.', ModelError),
        ):
            with self.subTest(question=question, answer_scope=answer_scope, option=option, hint=hint):
                verify_calls = []
                def verify(current, slots, **kwargs):
                    verify_calls.append(kwargs)
                    return [FrozenObjection(0, option, 'no_requested_evidence', hint)]
                cycle = SimpleNamespace(verify=verify, repair=lambda *a, **kw: self.fail('must not repair'))
                adapter = FrozenSingleSource(engine, None)
                with self.assertRaises(error) as caught:
                    adapter.review(cycle, envelope, catalog, body, question=question, answer_scope=answer_scope)
                self.assertEqual(len(verify_calls), 1)
                self.assertEqual(getattr(caught.exception, 'empty_ground', False), error is SemanticUnavailable)
        self.assertEqual(checks, ['frozen_answer_no_requested_evidence'])

    def test_supported_partial_answer_keeps_normal_scope_repair(self):
        records = [{'role': 'source', 'text': 'An established result and neighboring material.'}]
        envelope = FrozenSourceEnvelope.bind('fixture', [('turn', records)])
        catalog = SimpleNamespace(records=records, bases=[{} for _ in records], fragments=[SimpleNamespace(option=0, record_index=0)])
        initial = dict(text='Result with unrelated details.', question=None, support_fragments=[0])
        corrected = dict(text='Established result.', question=None, support_fragments=[0])
        observed = []
        def verify(current, slots, **kwargs):
            observed.append(('verify', slots[0][1]['text']))
            return [FrozenObjection(0, 0, 'scope_mismatch', 'Drop unrelated clause.')] if len(observed) == 1 else []
        def repair(*args):
            observed.append(('repair',))
            return {0: {'thoughts': [corrected], 'needs_detail': None}}
        engine = SimpleNamespace(_emit=lambda *a, **kw: None,
                                 _bind_constructed_drafts=lambda rows, *a, **kw: (rows,))
        adapter = FrozenSingleSource(engine, None)
        self.assertEqual(adapter.review(SimpleNamespace(verify=verify, repair=repair), envelope, catalog,
                         {'thoughts': [initial], 'needs_detail': None}, question='What was the result?',
                         answer_scope=True), [corrected])
        self.assertEqual(observed, [('verify', initial['text']), ('repair',), ('verify', corrected['text'])])


    def test_post_bind_target_review_diagnostics_distinguish_turn_response_and_later_failure(self):
        import json
        from unittest.mock import patch
        from .. import query_timing as timing

        marker = 'PRIVATE_TARGET_FAILURE_SENTINEL'
        question = f'What is the second label? {marker}'
        envelope = FrozenSourceEnvelope.bind('fixture', [('capture-question', [])])
        target = {'question': question, 'text': marker}
        for case, phase, category, kind in (
            ('transport', 'target_review_turn', 'connection', ConnectionError),
            ('invalid_shape', 'target_review_response', 'contract', ModelError),
            ('invalid_coverage', 'target_review_response', 'contract', ModelError),
            ('later_local', 'post_bind_reuse', 'invalid_state', ValueError),
        ):
            with self.subTest(case=case):
                calls, logs = [], []
                def turn(request, **_):
                    calls.append(request['operation'])
                    if case == 'transport':
                        raise ConnectionError(f'token={marker} /private/{marker}')
                    if case == 'invalid_shape':
                        return {'verdict': marker}
                    if case == 'invalid_coverage':
                        return {'verdict': 'same', 'answer_coverage': []}
                    return {'verdict': 'different', 'answer_coverage': []}

                with patch.object(timing, '_write_line', logs.append), timing.bind(
                        trace_id='a'*32, run_id='b'*32):
                    with self.assertRaises(kind), timing.span('answer'):
                        timing.answer_checkpoint('post_bind_reuse')
                        with FrozenApplicationCycle(lambda: nullcontext(SimpleNamespace(turn=None)),
                                                    lambda: nullcontext(SimpleNamespace(turn=turn))) as cycle:
                            cycle._envelope = envelope
                            self.assertEqual(cycle.verify_target(envelope, question, target, {}, reuse=True),
                                             'different')
                        raise ValueError(marker)
                self.assertEqual(calls, ['verify_target'])
                event, = logs
                self.assertNotIn(marker.encode(), event)
                self.assertNotIn(kind.__name__.encode(), event)
                event = json.loads(event)
                self.assertEqual((event['stage'], event['status'], event['failure_phase'],
                                  event['failure_category'], event['trace_id'], event['run_id']),
                                 ('answer', 'failed', phase, category, 'a'*32, 'b'*32))

    def test_existing_surrogate_requires_evidence_even_with_exact_question(self):
        question = 'What is the second label?'
        envelope = FrozenSourceEnvelope.bind('fixture', [('capture-question', [])])
        target = {'question': question, 'text': 'It is mentioned in the account.'}
        verified = []
        def reject(request, *, tools, dispatch):
            verified.append(request)
            return {'verdict': 'different', 'answer_coverage': []}
        with FrozenApplicationCycle(lambda: nullcontext(SimpleNamespace(turn=lambda *a, **kw: None)),
                                    lambda: nullcontext(SimpleNamespace(turn=reject))) as cycle:
            cycle._envelope = envelope
            self.assertFalse(cycle.verify_exact_reuse(envelope, question, target))
            self.assertEqual(cycle.verify_target(envelope, question, target, {}, reuse=True), 'different')
        self.assertTrue(verified[0]['code_validation']['exact_question'])
        self.assertEqual(len(verified), 2, 'each already existing target review is still one turn')
        for request in verified:
            self.assertEqual(request['question'], question)
            self.assertNotIn('question', request['target'])
            self.assertIn('even if the saved question is identical', request['instruction'])
            self.assertIn('mentions the subject or gives adjacent material', request['instruction'])
            self.assertIn('previous answer exactly as it would be returned', request['instruction'])
            self.assertNotIn('same subject, including a paraphrase', request['instruction'])

    def test_anchored_identity_gap_and_dated_open_answer_bind_but_blended_gap_cannot(self):
        fact = '18 ноября 2026 года Аркадий обсуждал с Мирой подсветку зала.'
        narrow, broad, ungrounded = 'Кто такая Мира?', 'Что известно про Миру?', 'Кто такая Рада?'
        gap = 'В источниках не сказано, кто такая Мира.'
        blended = fact + ' ' + gap
        calls = []
        outer = self
        cases = (
            ('automatic', narrow, gap, 'explicit_gap'),
            ('direct', narrow, gap, 'explicit_gap'),
            ('direct', broad, fact, 'supported'),
            ('automatic', narrow, blended, 'reject_unbound_extra'),
            ('direct', narrow, blended, 'reject_unbound_extra'),
            ('direct', ungrounded, 'Не сказано, кто такая Рада.', 'no_grounded_referent'),
        )
        for path, question, answer, expected in cases:
            catalog = SimpleNamespace(records=[{'role': 'question', 'text': question},
                                              {'role': 'source', 'text': fact}],
                                      bases=[{}, {}], fragments=[SimpleNamespace(option=0, record_index=1)])
            packet = [{'role': 'question', 'text': question},
                      {'role': 'source', 'fragments': [{'option': 0, 'text': fact}]}]
            envelope = FrozenSourceEnvelope.bind('fixture', [('capture-question', packet)])
            draft = {'text': answer, 'question': None, 'support_fragments': [0]}

            def review(request, **_):
                calls.append((path, request['operation']))
                outer.assertEqual(request['snapshot']['slots']['capture-question'][0]['text'], question)
                if expected == 'no_grounded_referent':
                    return {'accepted': [], 'answer_coverage': [], 'objections': [
                        {'slot': 0, 'option': 0, 'reason': 'no_requested_evidence',
                         'repair_hint': 'The only cited person is not the requested referent.'}]}
                bound = (coverage('supported', 'Что известно', fact, 0, fact) if expected == 'supported'
                         else coverage('explicit_gap', 'Кто такая Мира', gap, 0, 'с Мирой'))
                return {'accepted': [0], 'objections': [], 'answer_coverage': [bound]}

            bound, audits = [], []
            engine = SimpleNamespace(_emit=lambda stage, **details: audits.append((stage, details)),
                                     _bind_constructed_drafts=lambda rows, *a, **kw: (bound.extend(rows) or rows,))
            with self.subTest(path=path, expected=expected), FrozenApplicationCycle(
                    lambda: nullcontext(SimpleNamespace()),
                    lambda: nullcontext(SimpleNamespace(turn=review))) as cycle:
                cycle._envelope = envelope
                cycle._broker = SimpleNamespace(engine=engine, seal=lambda: None)
                action = lambda: FrozenSingleSource(engine, None).review(
                    cycle, envelope, catalog, {'thoughts': [draft], 'needs_detail': None},
                    question=question, answer_scope=True)
                if expected == 'reject_unbound_extra':
                    with self.assertRaisesRegex(ModelError, 'gap-only answer contains unbound prose'):
                        action()
                    self.assertEqual(bound, [])
                elif expected == 'no_grounded_referent':
                    with self.assertRaises(SemanticUnavailable):
                        action()
                    self.assertEqual(bound, [])
                else:
                    self.assertEqual(action(), [draft])
                    self.assertEqual(bound, [draft])
                self.assertNotIn(fact, str(audits))
                self.assertNotIn(gap, str(audits))
                self.assertNotIn(question, str(audits))
        self.assertEqual(calls, [(path, 'verify') for path, *_ in cases])

    def test_answer_projection_blinds_parent_order_and_labels_without_shifting_options(self):
        import copy
        import json
        from hashlib import sha256

        asked = 'Who is she?'
        resolved = 'Who is Mira, the named coauthor?'
        gap = 'The available record does not identify who she is.'
        chronology = [
            {'role':'source', 'dialogue_context':'preceding',
             'fragments':[{'option':0, 'text':'Mira and Arkady discussed lighting.'}]},
            {'role':'context', 'dialogue_context':'trigger',
             'fragments':[{'option':1, 'text':'The publication lists Mira as a coauthor.'}]},
        ]
        cards = [
            {'role':'material', 'questions':['This is the answer'], 'question_ground_candidate':True,
             'fragments':[{'option':7, 'text':'The exhibition lighting was discussed.'}]},
            {'role':'material', 'questions':['Secondary label'],
             'fragments':[{'option':8, 'text':'The publication lists Mira as a coauthor.'}]},
        ]
        first = [{'role':'question','text':asked}, chronology[0], cards[0], chronology[1], cards[1]]
        swapped = copy.deepcopy([{'role':'question','text':asked}, chronology[0], cards[1], chronology[1], cards[0]])
        swapped[1]['dialogue_context'], swapped[3]['dialogue_context'] = 'trigger', 'preceding'
        swapped[2]['questions'] = ['Different derived answer']
        swapped[2]['question_ground_candidate'] = True
        swapped[4].pop('question_ground_candidate')
        requests, audits, canonical = [], [], []

        def digest(obj):
            return sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(',', ':'),
                                     allow_nan=False).encode()).hexdigest()

        def reviewer(request, **_):
            requests.append(request)
            claim = coverage('explicit_gap', asked, gap, 1, 'Mira')
            if request['operation'] == 'verify_target':
                return {'verdict': 'same', 'answer_coverage': [claim]}
            return {'accepted':[0], 'objections':[], 'answer_coverage':[claim]}

        owner = SimpleNamespace(_emit=lambda stage, **fields: audits.append((stage, fields)))
        for records in (first, swapped):
            envelope = FrozenSourceEnvelope.bind('fixture', [('capture-question', records)])
            canonical.append(envelope)
            with FrozenApplicationCycle(lambda: nullcontext(SimpleNamespace()),
                                        lambda: nullcontext(SimpleNamespace(turn=reviewer))) as cycle:
                cycle._envelope = envelope
                cycle._broker = SimpleNamespace(engine=owner, seal=lambda: None)
                draft = {'question': resolved, 'text': gap, 'support_fragments': [1]}
                self.assertEqual(cycle.verify(envelope, [(0, draft)], question=resolved), [])
                self.assertEqual(cycle.verify_target(envelope, resolved,
                    {'id':'prior','version':1,'text':gap,'question':resolved}, draft, reuse=True), 'same')
            self.assertEqual(json.loads(envelope.payload)['slots']['capture-question'], records)
        self.assertNotEqual(canonical[0].digest, canonical[1].digest)
        self.assertEqual(requests[0], requests[2])
        self.assertEqual(requests[1], requests[3])
        for index, request in enumerate(requests):
            self.assertEqual(request['question'], asked)
            self.assertNotIn(resolved, str(request))
            self.assertNotIn('dialogue_context', str(request))
            self.assertNotIn('question_ground_candidate', str(request))
            self.assertNotIn('This is the answer', str(request))
            self.assertNotIn('exact_question', request['code_validation'])
            shown = request['snapshot']['slots']['capture-question']
            self.assertEqual([row['fragments'][0]['option'] for row in shown[1:3]], [0, 1])
            self.assertEqual({f['option']: f['text'] for row in shown for f in row.get('fragments', ())},
                             {f['option']: f['text'] for row in first for f in row.get('fragments', ())})
            self.assertIn(1, request['referent_options'])
            self.assertEqual(request['snapshot_sha256'], digest(request['snapshot']))
            fields = audits[index][1]
            self.assertEqual(fields['snapshot_sha256'], canonical[index//2].digest)
            self.assertEqual(fields['review_view_sha256'], digest(request))
            self.assertNotIn(gap, str(fields))

    def test_assertion_target_review_keeps_existing_packet_and_question(self):
        import json

        question = 'An assertion for review.'
        record = {'role':'verified_assertion', 'text':question, 'dialogue_context':'verified_assertion_basis'}
        envelope = FrozenSourceEnvelope.bind('fixture', [('capture-question', [record])])
        requests = []
        def reviewer(request, **_):
            requests.append(request)
            return {'verdict':'same'}

        with FrozenApplicationCycle(lambda: nullcontext(SimpleNamespace()),
                                    lambda: nullcontext(SimpleNamespace(turn=reviewer))) as cycle:
            cycle._envelope = envelope
            self.assertEqual(cycle.verify_target(envelope, question, {'question':question,'text':question},
                                                 {}, reuse=True, assertion=True), 'same')
        request, = requests
        self.assertEqual(request['snapshot'], json.loads(envelope.payload))
        self.assertEqual(request['target']['question'], question)
        self.assertNotIn('referent_options', request)

    def test_positive_coverage_binds_exact_original_quote_answer_and_selected_basis(self):
        from ..frozen_application_cycle import _answer_coverage

        original = 'What is stated about the time and location?'
        answer = 'It opens at seven.'
        records = [{'role': 'question', 'text': original},
                   {'role': 'source', 'fragments': [{'option': 1, 'text': 'Opening time: seven.'},
                                                    {'option': 2, 'text': 'An unrelated source.'}]}]
        snapshot = {'slots': {'capture-question': records}}
        kept = coverage('supported', 'time', answer, 1, 'seven')
        _answer_coverage({'answer_coverage': [kept]}, snapshot, 'What is its full schedule?', answer, [1])
        for malformed in ([], [kept, kept], [{**kept, 'mode': 'unknown'}],
                          [{**kept, 'request_quote': 'full schedule'}],
                          [{**kept, 'answer_quote': 'It opens at eight.'}],
                          [{**kept, 'basis_options': [2]}], [{**kept, 'basis_options': [True]}],
                          [{**kept, 'basis_options': [1, 1]}],
                          [{**kept, 'evidence_role': 'referent_anchor'}],
                          [{**kept, 'source_option': 2}],
                          [{**kept, 'source_quote': 'An unrelated source.'}]):
            with self.subTest(malformed=malformed), self.assertRaises(ModelError):
                _answer_coverage({'answer_coverage': malformed}, snapshot,
                                 'What is its full schedule?', answer, [1])

    def test_answer_reuse_requires_own_coverage_without_extra_turn(self):
        question, text = 'When can I get through the gate?', 'The gate opens at seven.'
        packet = [{'role': 'question', 'text': question},
                  {'role': 'source', 'fragments': [{'option': 0, 'text': text}]}]
        envelope = FrozenSourceEnvelope.bind('fixture', [('capture-question', packet)])
        target = {'text': text, 'id': 'prior', 'version': 1, 'question': 'When does the gate open?'}
        returned = [
            {'verdict': 'same'},
            {'verdict': 'same', 'answer_coverage': [
                coverage('supported', 'When', 'at seven', 0, 'at seven')]},
        ]
        calls = []

        def review(request, **_):
            calls.append(request['operation'])
            return returned.pop(0)

        with FrozenApplicationCycle(lambda: nullcontext(SimpleNamespace()),
                                    lambda: nullcontext(SimpleNamespace(turn=review))) as cycle:
            cycle._envelope = envelope
            with self.assertRaises(ModelError):
                cycle.verify_exact_reuse(envelope, question, target)
            self.assertEqual(cycle.verify_target(envelope, question, target, {}, reuse=True), 'same')
        self.assertEqual(calls, ['verify_target', 'verify_target'])

    def test_literal_bindings_allow_unicode_and_layout_not_punctuation_rewrites(self):
        from ..frozen_application_cycle import _answer_coverage
        snapshot = {'slots': {'capture-question': [
            {'role': 'question', 'text': 'Quand se réunit le café ?'},
            {'role': 'source', 'fragments': [{'option': 0, 'text': 'Le café se réunit lundi.'}]},
        ]}}
        answer = 'Café « Élan » : lundi, à 18 h.'
        received = coverage('supported', 'Quand se re\u0301unit', 'lundi, à 18 h',
                            0, 'lundi')
        _answer_coverage({'answer_coverage': [received]}, snapshot, 'When?', answer, [0])
        with self.assertRaises(ModelError):
            _answer_coverage({'answer_coverage': [{**received, 'answer_quote': 'lundi; à 18 h'}]},
                             snapshot, 'When?', answer, [0])

    def test_one_off_recurrence_partial_and_explicit_gap_are_independent_bindings(self):
        from ..frozen_application_cycle import _answer_coverage
        one_time = 'Le 3 juin, Sana et Luc ont préparé le jardin commun.'
        repeating = 'Le collectif entretient le jardin tous les samedis.'
        options = [{'option': 0, 'text': one_time}, {'option': 1, 'text': repeating}]
        cases = (
            ('Quand Sana et Luc ont-ils préparé le jardin et avec quel outil ?',
             'Le 3 juin.', 'Quand', [0], 'supported'),
            ('À quelle fréquence le collectif entretient-il le jardin ?',
             'Tous les samedis.', 'À quelle fréquence', [1], 'supported'),
            ('Quel outil Sana et Luc ont-ils utilisé ?',
             "L’outil utilisé n’est pas indiqué.", 'outil', [0], 'explicit_gap'),
        )
        for question, answer, quote, refs, mode in cases:
            snapshot = {'slots': {'capture-question': [
                {'role': 'question', 'text': question}, {'role': 'source', 'fragments': options}]}}
            binding = coverage(mode, quote, answer, refs[0], options[refs[0]]['text'])
            with self.subTest(mode=mode, question=question):
                _answer_coverage({'answer_coverage': [binding]}, snapshot, question, answer, refs)

    def test_exact_same_reviewed_prose_must_keep_dependencies_and_event_time(self):
        from ..capture_question_research import _keeps_current_answer_review

        original = SimpleNamespace(text='The result as discussed.', bases=[{'thought_id': 'A', 'version': 2}],
                                   metadata={'event_time': {'local_date': '2026-11-24', 'precision': 'day'}})
        draft = {'text': original.text, 'event_time': {'local_date': '2026-11-24', 'precision': 'day'}}
        self.assertTrue(_keeps_current_answer_review(original, draft, original.bases))
        self.assertFalse(_keeps_current_answer_review(original, draft, [{'thought_id': 'A', 'version': 3}]))
        self.assertFalse(_keeps_current_answer_review(original,
                         {**draft, 'event_time': {'local_date': '2026-11-25'}}, original.bases))
        self.assertFalse(_keeps_current_answer_review(original, {**draft, 'text': 'Something else.'}, original.bases))


if __name__ == '__main__':
    unittest.main()
