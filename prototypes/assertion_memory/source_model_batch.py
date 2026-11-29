"""Combine initial construction requests from already admitted source jobs."""
from concurrent.futures import Future
from dataclasses import dataclass
import json
from threading import Condition

from .model import ModelContextExceeded, ModelError, ModelRequest
from .thought_processing_selection import canonical_session_id
from .thought_source_policy import event_eligibility

COLLECTION_SECONDS = 0.1
MAX_BATCH_CHARACTERS = 48000
MAX_EXPLICIT_BATCH_CHARACTERS = 256000


def pending_sources(queue, session_id, event_ids, *, capture_batch_id=None):
    events = []
    now = queue._time()
    for event_id in event_ids:
        event = queue.get_event(event_id)
        job = queue.get(event_id)
        if event is None or canonical_session_id(event) != session_id or not event_eligibility(event)['allowed']:
            raise ValueError(f'source event is outside the admitted session: {event_id}')
        if event.metadata.get('capture_batch_id') != capture_batch_id:
            raise ValueError('source event belongs to a different capture dispatch mode')
        if (job is None or job.event_id != event_id or job.phase != 'extract'
                or job.extracted_ids or not _is_ready(queue, job, now)):
            raise ValueError(f'source event is not ready for initial generation: {event_id}')
        events.append(event)
    if capture_batch_id is not None:
        return events  # exact producer order, not adjacent clocks
    return sorted(events, key=lambda event: (
        event.metadata.get('source_message_at') or event.recorded_at, event.id))


def _is_ready(queue, job, now):
    return (job.status == 'waiting_model'
            or (job.status == 'pending' and job.available_at <= now)
            or (job.status == 'running' and job.attempts < queue._max_attempts
                and queue._has_expired_claim(job.id, now)))


class PreparedSourceGroup:
    def __init__(self, requests, drafts):
        self.drafts = {bindings[0]['event_id']: (request, tuple(bindings), draft)
                       for (request, bindings), draft in zip(requests, drafts, strict=True)}

    def submit(self, request, bindings, generate):
        prepared = self.drafts.get(bindings[0]['event_id'])
        if prepared is None or prepared[:2] != (request, tuple(bindings)):
            raise ValueError('source request changed after group generation')
        return prepared[2]


@dataclass(frozen=True)
class SourceDraft:
    body: str
    run_id: str
    source: str


class SourceModelBatch:
    def __init__(self, capacity):
        self.capacity = capacity
        self.condition = Condition()
        self.pending = {}

    def submit(self, request, bindings, generate):
        result = Future()
        entry = (request, bindings, result)
        with self.condition:
            group = self.pending.setdefault(request.instructions, [])
            group.append(entry)
            if len(group) > 1:
                self.condition.notify_all()
                owner = False
            else:
                owner = True
                self.condition.wait_for(lambda: len(group) >= self.capacity, timeout=COLLECTION_SECONDS)
                self.pending.pop(request.instructions)
        if owner:
            self._deliver(group, generate)
        return result.result()

    def _deliver(self, group, generate):
        if len(group) == 1:
            group[0][2].set_result(None)
            return
        try:
            drafts = generate_source_drafts([(request, bindings) for request, bindings, _ in group], generate)
        except BaseException as error:
            # Every lane must be released even when the provider is cancelled.
            for _, _, result in group:
                result.set_exception(error)
        else:
            for (_, _, result), draft in zip(group, drafts, strict=True):
                result.set_result(draft)

def generate_source_drafts(group, generate, *, max_characters=MAX_BATCH_CHARACTERS, exact=False,
                           joint_capture=False):
    if joint_capture and not exact:
        raise ValueError('Joint capture analysis requires an exact source group')
    records, bindings, schemas = [], [], {}
    for index, (request, source_bindings) in enumerate(group, 1):
        source = f'source_{index}'
        records.append({'source': source, 'records': request.records})
        bindings.extend(source_bindings)
        schemas[source] = request.response_schema
    if exact:
        records = _share_fragment_text(records)
    characters = len(json.dumps(records, ensure_ascii=False))
    if characters > max_characters:
        if exact:
            raise ModelError(f'Exact source group contains {characters} input characters, above {max_characters}')
        return [None] * len(group)
    analysis = (
        'Read the primary records of the complete capture together. Keep each distinct '
        'retention-eligible durable meaning once under the source that directly established it, '
        'not under an echo, paraphrase, or acknowledgment. Apply the shared retention rule even '
        'to unique content. When retaining an observed outcome, keep the source-provided identity '
        'of the execution or observation if it distinguishes that specific result from another '
        'execution of the same activity. Keep the measured outcome and explicit coverage limits '
        'with it. Omit identifiers that only label a display or message. Other cases may help '
        'compare meanings but never supply separate '
        'citation evidence for this case. Keep the wording no more specific than this case’s '
        'own records justify. If a label, identity, timing or premise appears only in another '
        'case, leave it unspecified here rather than copying or inferring it. '
        if joint_capture else 'Apply these rules to each source independently. ')
    instructions = (group[0][0].instructions + '\n' + analysis +
                    'Return a JSON object keyed by the supplied source names. For each retained '
                    'draft use only the records of that source as evidence. Fragment numbers are '
                    'local to each source. Include every source, even if its thoughts are empty.')
    if exact:
        instructions += (' The first record supplies a shared text catalog. Each fragment has a '
                         'text_index into that catalog. Read its text there and cite only its local option.')
    request = ModelRequest('Construct thoughts for multiple source messages', records, instructions,
                           usage_task='Construct thought',
                           response_schema={'type': 'object', 'properties': schemas,
                                            'required': list(schemas), 'additionalProperties': False})
    try:
        body, run_id = generate(request, bindings)
        results = json.loads(body)
    except (ModelContextExceeded, json.JSONDecodeError) as error:
        if exact:
            raise ModelError(f'Exact source group provider failure: {type(error).__name__}') from error
        return [None] * len(group)
    if not isinstance(results, dict) or set(results) != set(schemas):
        if exact:
            received = len(results) if isinstance(results, dict) else 0
            raise ModelError(f'Exact source group expected {len(schemas)} labeled results and received {received}')
        return [None] * len(group)
    return [SourceDraft(json.dumps(results[source], ensure_ascii=False), run_id, source)
            if isinstance(results[source], dict) else None for source in schemas]


def _share_fragment_text(cases):
    """Represent identical text once while preserving every local fragment option."""
    text_ids = {}
    shared_cases = []
    for case in cases:
        records = []
        for record in case['records']:
            fragments = record.get('fragments')
            if fragments is not None:
                fragments = [{'option': fragment['option'],
                              'text_index': text_ids.setdefault(fragment['text'], len(text_ids))}
                             for fragment in fragments]
                record = dict(record, fragments=fragments)
            records.append(record)
        shared_cases.append(dict(case, records=records))
    return [{'fragment_texts': list(text_ids)}, *shared_cases]



class CaptureCoverageRejected(ModelError):
    """The independent reviewer returned a valid semantic rejection."""
    def __init__(self, message, *, feedback=(), approved=()):
        super().__init__(message)
        self.feedback=tuple(feedback)
        self.approved=tuple(approved)


def verify_capture_group_coverage(group, drafts, generate, *, allow_discard=True, grounded_repair=False):
    """Check omission once against the exact batch; do not alter any source's evidence."""
    from .thought_engine_contract import RAW_PASSAGE
    from .dialogue import SOURCE_RETENTION_RULES

    cases, bindings, proposed = [], [], []
    for index, ((request, source_bindings), draft) in enumerate(zip(group, drafts, strict=True), 1):
        source = f'source_{index}'
        if draft.source != source:
            raise ModelError('Capture package coverage source labels changed')
        body = json.loads(draft.body)
        if (not isinstance(body, dict) or set(body) != {'thoughts', 'needs_detail'}
                or not isinstance(body['thoughts'], list) or body['needs_detail'] is not None):
            raise ModelError('Invalid capture package draft')
        proposed.append(body)
        cases.append({'source': source, 'records': request.records, 'proposed_thoughts': body})
        bindings.extend(source_bindings)
    task = 'Verify source thought batch'
    instructions = SOURCE_RETENTION_RULES + RAW_PASSAGE + (
        'Review coverage across the complete admitted capture package, not independently per source. '
        'A retained draft may cover the same meaning repeated in another source. An empty source '
        'draft list is valid if it adds no material change or its eligible meaning is already '
        'represented with appropriate scope and qualifications by another source draft. '
        + ('First list any ineligible or unsupported draft in discard_drafts by source and zero-based index. '
           'A speculative match or a task-only search update with no lasting significance '
           'does not contribute to material coverage. Judge completeness after discarding '
           'ineligible drafts. Assess each remaining meaning and its qualifications on its own '
           'evidence. Uncertainty about one claim is not a missing qualification of another. '
           if allow_discard else
           'These selected drafts already passed source-local entailment. This is a coverage-only recheck. '
           'Do not remove any further drafts: discard_drafts must be empty. ')
        +
        'Reject if any distinct admissible meaning, correction, evidence that materially changes '
        'confidence, or necessary qualification is missing after discarding those drafts. Other cases are not '
        'citation evidence for a draft: use its own fragment options when assessing coverage, '
        'and do not output new drafts or rewrite any draft. '
        'Each fragment option is local to its case; text_index points into the shared text catalog.')
    labels={case['source']:i for i,case in enumerate(cases)}
    discard={'type':'object','properties':{'source':{'type':'string','enum':list(labels)},
                          'index':{'type':'integer','minimum':0}},
             'required':['source','index'],'additionalProperties':False}
    schema={'type':'object','properties':{'verdict':{'type':'string','enum':['accept','reject']},'text':{'type':'string'},
                                         'discard_drafts':{'type':'array','items':discard}},
            'required':['verdict','text','discard_drafts'],'additionalProperties':False}
    snapshot=_share_fragment_text(cases)
    if grounded_repair:
        from .turn_source.capture_repair import REASON_CODES, REPAIR_ACTIONS, MAX_FEEDBACK
        schema['properties']['repair_feedback']={'type':'array','maxItems':MAX_FEEDBACK,
            'items':{'type':'object','properties':{
                'reason':{'type':'string','enum':sorted(REASON_CODES)},
                'action':{'type':'string','enum':sorted(REPAIR_ACTIONS)},
                'source':{'type':'string','enum':list(labels)},
                **{key:{'type':'integer','minimum':0} for key in
                   ('record','option','draft','start','end')}},
                'required':['reason','action','source','record','option','draft','start','end'],
                'additionalProperties':False}}
        schema['properties']['approved_drafts']={'type':'array','maxItems':64,'items':discard}
        schema['required'].extend(('repair_feedback','approved_drafts'))
        instructions += (' On a semantic rejection give one or more repair_feedback entries; '
            'each entry identifies a reason and bounded action, the exact existing source, zero-based '
            'record and fragment option, and zero-based draft index with start/end character offsets '
            'in that draft (end exclusive). No quoted material or proposed facts in feedback. '
            'On rejection list only individually supported and admissible drafts in approved_drafts, '
            'using their exact source and draft index. Do not approve anything uncertain. '
            'On acceptance repair_feedback and approved_drafts are empty.')
    result, _ = generate(ModelRequest(task, snapshot, instructions,
                                     usage_task='Verify thought', response_schema=schema), bindings)
    response = json.loads(result)
    expected_fields={'verdict','text','discard_drafts'}
    if grounded_repair:
        expected_fields.update(('repair_feedback','approved_drafts'))
    if (not isinstance(response, dict) or set(response) != expected_fields
            or response['verdict'] not in ('accept', 'reject')
            or not isinstance(response['text'], str) or not response['text'].strip()
            or not isinstance(response['discard_drafts'],list)):
        if grounded_repair:
            from .turn_source.capture_repair import RepairInvalidReviewer
            raise RepairInvalidReviewer('invalid independent coverage verdict')
        raise ModelError('Invalid capture package coverage verdict')
    feedback=()
    if grounded_repair:
        from .turn_source.capture_repair import validate_feedback
        feedback=validate_feedback(response['repair_feedback'],snapshot,
                     rejected=response['verdict']=='reject',
                     proposed=dict(zip(labels,proposed,strict=True)))
    def selection(items, message):
        if type(items) is not list:
            raise ModelError(message)
        result=set()
        for point in items:
            if (not isinstance(point,dict) or set(point)!={'source','index'}
                    or not isinstance(point['source'],str) or point['source'] not in labels
                    or type(point['index']) is not int):
                raise ModelError(message)
            i,j=labels[point['source']],point['index']
            if (i,j) in result or not 0<=j<len(proposed[i]['thoughts']):
                raise ModelError(message)
            result.add((i,j))
        return result

    try:
        discarded=selection(response['discard_drafts'],'Invalid capture package draft selection')
        approved=(selection(response['approved_drafts'],'Invalid reviewer-approved draft selection')
                  if grounded_repair else set())
        targeted={(labels[entry[2]],entry[5]) for entry in feedback}
        if (approved & (discarded|targeted) or len(approved)>64 or
                response['verdict']=='accept' and approved):
            raise ModelError('Inconsistent reviewer approval')
    except ModelError as exc:
        if grounded_repair:
            from .turn_source.capture_repair import RepairInvalidReviewer
            raise RepairInvalidReviewer('invalid reviewer disposition') from exc
        raise
    if discarded and not allow_discard:
        raise ModelError('Capture package coverage-only recheck cannot change drafts')
    if response['verdict'] != 'accept':
        subset=tuple(SourceDraft(json.dumps(dict(body,thoughts=[item for j,item in enumerate(body['thoughts'])
                    if (i,j) in approved]),ensure_ascii=False),draft.run_id,draft.source)
                    for i,(body,draft) in enumerate(zip(proposed,drafts,strict=True)))
        raise CaptureCoverageRejected('Capture package omitted eligible meaning',
                                      feedback=feedback,approved=subset)
    return [SourceDraft(json.dumps(dict(body,thoughts=[item for j,item in enumerate(body['thoughts'])
                        if (i,j) not in discarded]),ensure_ascii=False),draft.run_id,draft.source)
            for i,(body,draft) in enumerate(zip(proposed,drafts,strict=True))]
