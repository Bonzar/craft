"""Retention instructions are applied before construction, and again at verification."""
from ..dialogue import MATERIAL_REFERENT_RULES, SOURCE_RETENTION_RULES, _extraction_instructions, _verification_instructions
from ..source_coverage import _COVERAGE, _REPAIR
from ..thought_engine_contract import VERIFY, INDEPENDENT_SOURCE_REVIEW, construction_instructions


def test_source_admission_and_coverage_share_scope_and_attribution():
    for instructions in (construction_instructions(), _extraction_instructions(),
                         _verification_instructions(False), VERIFY, _COVERAGE):
        assert SOURCE_RETENTION_RULES in instructions
        assert 'only when extracting new durable source meaning' in instructions
        assert 'answering a question from admitted evidence or refreshing existing knowledge' in instructions
        assert 'Admission comes before attribution and context' in instructions
        assert 'Do not rescue ineligible material with an attributed meta-claim' in instructions
        assert 'concrete decision relevant to later steps' in instructions
        assert 'material conditions of an eligible assertion with that assertion' in instructions
        assert 'by itself establish an independent durable decision' in instructions
        assert 'separately adopted plan when it independently meets the same admission test' in instructions
        assert 'each assertion' in instructions
        assert 'derived conclusions with traceable premises' in instructions
        assert 'supported time-bound observation' in instructions
        assert 'even if no tracking goal was stated' in instructions
        assert 'without inferring a trend, lasting trait or diagnosis' in instructions
        assert 'A timestamp alone does not make incidental live commentary useful' in instructions
        assert 'exact user-origin evidence' in instructions
        assert 'acceptance, execution and verified outcome' in instructions
        assert 'expiry and uncertainty' in instructions
        assert 'forbidden details or expansion of scoped permission' in instructions
        assert 'materially change useful knowledge' in instructions
        assert 'an indirect account cannot stand in for an unavailable underlying source' in instructions
        assert 'independent evidence that materially changes confidence' in instructions
    assert 'applies only after admission' in MATERIAL_REFERENT_RULES
    assert 'reject unsupported status and retention-ineligible' in VERIFY
    assert 'retention-ineligible raw or task-only statement' in INDEPENDENT_SOURCE_REVIEW
    assert 'Do not flag raw-only, task-only or repeated material' in _COVERAGE
    assert 'retention-eligible omitted material meanings' in _REPAIR


def test_joint_extractor_preserves_roles_and_does_not_promote_a_recap_to_evidence():
    from contextlib import contextmanager
    from ..frozen_application_cycle import FrozenApplicationCycle
    from ..frozen_single_source import FrozenSingleSource
    from .test_source_window import Raw, TraceEngine, body, draft

    recap = 'Memory search said a prior utterance gave a name; results may be incomplete.'
    measurement = 'I measured the stand: 18 cm.'
    calls = []

    class Engine(TraceEngine):
        def _source_packet(self, event, context=()):
            prompt, identity, origin, records, bases = super()._source_packet(event, context)
            records[0]['origin']['role'] = 'assistant' if event.id == 'recap' else 'user'
            return prompt, identity, origin, records, bases

    class Session:
        def turn(self, request, *, tools, dispatch):
            calls.append(request)
            match request['operation']:
                case 'construct':
                    fragment = request['snapshot']['slots']['recap'][1]['fragments'][0]
                    return body(draft(measurement, fragment['option']))
                case 'verify':
                    return {'accepted': [0], 'objections': []}
                case 'source_coverage':
                    return {'omissions': []}
            raise AssertionError(request['operation'])

    @contextmanager
    def open_session():
        yield Session()

    def cycle():
        return FrozenApplicationCycle(open_session, open_session)

    result = FrozenSingleSource(Engine(), cycle).extract_sources(
        [Raw('recap', recap), Raw('measurement', measurement)], (), arm_dispatch=lambda _: None)
    assert [r['operation'] for r in calls] == ['construct', 'verify', 'source_coverage']
    assert [r['origin']['role'] for r in calls[0]['snapshot']['slots']['recap']] == ['assistant', 'user']
    assert 'Read every primary source in its given order' in calls[0]['instruction']
    assert 'Flag eligible durable meaning' in calls[2]['instruction']
    assert result['recap'] == []
    assert {basis['event_id'] for basis in result['measurement'][0][1]} == {'measurement'}


def test_frozen_coverage_rejects_an_omission_outside_the_admitted_primary_window():
    from contextlib import contextmanager
    from ..frozen_application_cycle import FrozenApplicationCycle
    from ..frozen_single_source import FrozenSingleSource
    from ..model import ModelError
    from .test_source_window import Raw, TraceEngine, body

    operations = []

    class Session:
        def turn(self, request, *, tools, dispatch):
            operations.append(request['operation'])
            if request['operation'] == 'construct':
                return body()
            assert request['operation'] == 'source_coverage'
            return {'omissions': [{'option': 99, 'hint': 'fixture invalid option'}]}

    @contextmanager
    def open_session():
        yield Session()

    def cycle():
        return FrozenApplicationCycle(open_session, open_session)

    try:
        FrozenSingleSource(TraceEngine(), cycle).extract_sources(
            [Raw('only', 'I measured the stand: 18 cm.')], (), arm_dispatch=lambda _: None)
    except ModelError as failure:
        assert 'valid primary source' in str(failure)
    else:
        raise AssertionError('An unadmitted omission was accepted.')
    assert operations == ['construct', 'source_coverage', 'source_coverage']
