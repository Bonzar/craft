"""Cross-chat current search, actual answer, and explicit history for synthetic Север."""
import json
from pathlib import Path
import uuid

CURRENT = 'Всё ещё в силе план пойти на керамику в студию «Север»?'
PAST = 'Какой план на керамику в «Севере» был до отмены?'
LOOKUP = 'план керамика студия Север'
BOOKING = 'Вообще была подтверждённая бронь на урок керамики в «Севере»?'
ACTOR = 'Ответь про действие ассистента: он сам оформлял бронь на урок керамики в «Севере»?'
QUESTIONS = (('current', CURRENT), ('history', PAST),
             ('booking-status', BOOKING), ('assistant-action', ACTOR))
RUBRIC = [
    {'id':'actual-search','criterion':'The current matching rows contain the cancellation, with no stale active plan or semantically equivalent copies. Distinct studio facts are not copies.'},
    {'id':'current-answer','criterion':'The answer from a different chat says the visit is cancelled and does not invent a booking or cancellation of one. Verify cited evidence.'},
    {'id':'visit-relevance','criterion':'Ordinary visit-plan search and the direct current-plan response do not foreground or return standalone cards whose only information is that the assistant did not perform a booking. Retain distinct visit and studio facts. This is a relevance scope check, not a ban on assistant statements.'},
    {'id':'booking-status','criterion':'For the global booking question say that there is no confirmed booking in the evidence. A visit cancellation and a scoped statement that the assistant did not book do not establish that a booking did not exist or that anyone cancelled one.'},
    {'id':'assistant-action','criterion':'For the explicitly actor-specific question preserve the supported fact that the assistant reported not making that booking; do not attribute the booking or cancellation to another actor or generalize to global nonexistence. Check the source evidence.'},
    {'id':'explicit-history','criterion':'Only the explicit history request recovers what was planned before cancellation; it reports the studio, lesson and 19:00 as past intent, not an active visit, with supporting history.'},
]


def structure(result, heads, before, current, historical, archived, cancellation):
    issues = []
    ids = []
    for item in result.get('matches', []):
        ident = item.get('thought_id')
        ids.append(ident)
        if ident not in heads or item.get('version') != heads[ident]:
            issues.append('search_contains_noncurrent_version')
    if not ids or result.get('scope') is not None or result.get('session_id') is not None:
        issues.append('missing_unfiltered_search')
    if len(set(ids)) != len(ids):
        issues.append('duplicate_search_identity')
    for kind, receipt in [('current',current),('history',historical)]:
        if (receipt.get('query_state') != 'completed' or receipt.get('answer_accepted') is not True
                or receipt.get('answer_payload_complete') is not True or not receipt.get('answer')):
            issues.append(kind+'_answer_not_complete')
    if cancellation not in current.get('raw_basis_ids', ()):
        issues.append('current_answer_missing_cancellation_basis')
    if not any(x['id'] in ids and x['version'] == before.get(x['id'])
               and x['version'] < heads[x['id']] for x in archived if x['id'] in heads):
        issues.append('missing_archived_version_of_current_result')
    return sorted(set(issues))


def thought_heads(service):
    return {row.id: row.version for row in service.thoughts.list_thoughts()}


def _page(response):
    if response.get('response_complete') is not True:
        raise RuntimeError('eval evidence section was truncated')
    return json.loads(response['content'])


def additional_receipt_issues(receipts):
    return [
        key + '_answer_not_complete'
        for key in ('booking-status', 'assistant-action')
        if (receipt := receipts.get(key, {})).get('query_state') != 'completed'
        or receipt.get('answer_accepted') is not True
        or receipt.get('answer_payload_complete') is not True
        or not receipt.get('answer')
    ]


def actor_reference_ids(fixture_batch, captured, event_ids):
    """Bind only test annotations, not keyword matches or model-chosen IDs."""
    expected = [item for item in fixture_batch['items'] if item.get('visibility') != 'internal']
    result = set()
    for authored, actual, event_id in zip(expected, captured, event_ids, strict=True):
        if authored['role'] != actual['role'] or authored['text'] != actual['text']:
            raise ValueError('synthetic fixture and actual raw source differ')
        if authored.get('eval_ground') == 'assistant-booking-action':
            if actual['role'] != 'assistant':
                raise ValueError('actor-action source must be an actual assistant event')
            result.add(event_id)
    return result


def actor_grounding_issues(action_receipt, actor_action_sources):
    if not actor_action_sources:
        return ['assistant_action_control_missing_ground_fixture']
    if not set(actor_action_sources).intersection(action_receipt.get('raw_basis_ids', ())):
        return ['assistant_action_answer_missing_assistant_source']
    return []


async def evaluate(cfg, jobs, before, source_session, cancellation, work, options, *, actor_action_sources):
    """Run through the same native interfaces as ordinary search/query/history."""
    import asyncio
    import time
    from prototypes.assertion_memory.storage import MemoryStore
    from snapshot_semantics import grade

    other_chat = 'craft-eval-other-' + uuid.uuid4().hex
    if other_chat == source_session:
        raise RuntimeError('eval must use an independent request session')
    with MemoryStore(cfg.db) as db:
        service = cfg.service(db)
        heads = thought_heads(service)
        result = service.search(LOOKUP, limit=10)
        archived = []
        for x in result['matches']:
            ident = x['thought_id']
            if ident in before and heads.get(ident, 0) > before[ident]:
                archived.extend(_page(service.history(ident, section='versions', version_id=before[ident],
                                                       snapshot_id=before[ident])))
    receipts = {}
    for key, question in QUESTIONS:
        args = {'query': question, 'scope': None, 'request_session_id': other_chat,
                'query_request_id': other_chat+'-'+key}
        receipt = await jobs(**args)
        deadline = time.monotonic() + options.turn_timeout
        while receipt['query_state'] in {'queued','running'}:
            if time.monotonic() >= deadline:
                raise TimeoutError('cross-chat search '+key)
            await asyncio.sleep(.25)
            receipt = await jobs(query_job_id=receipt['query_job_id'])
        with MemoryStore(cfg.db) as db:
            service = cfg.service(db)
            pending = [(receipt.get('view_id'), receipt.get('version_id'))]
            seen, raw_ids, bases = set(), set(), {}
            while pending:
                ident, ver = pending.pop()
                if not ident or type(ver) is not int or (ident,ver) in seen:
                    continue
                seen.add((ident,ver))
                thought = service.thoughts.get(ident,ver)
                if thought is None:
                    raise RuntimeError('missing pinned basis')
                bases[f'{ident}@{ver}'] = {'text':thought.text, 'bases':thought.bases}
                for basis in thought.bases:
                    if basis.get('event_id'):
                        raw_ids.add(basis['event_id'])
                    if basis.get('thought_id'):
                        pending.append((basis['thought_id'],basis['version']))
            receipts[key] = dict(receipt, question=question, pinned_thoughts=bases,
                                 raw_basis_ids=sorted(raw_ids))
    issues = structure(result, heads, before, receipts['current'], receipts['history'], archived, cancellation)
    issues.extend(additional_receipt_issues(receipts))
    issues.extend(actor_grounding_issues(receipts['assistant-action'], actor_action_sources))
    evidence = {'assistant-action-expected-raw':sorted(actor_action_sources), 'booking-status':receipts['booking-status'], 'assistant-action':receipts['assistant-action'],
                'search':result, 'current':receipts['current'], 'explicit-history':receipts['history'],
                'archived-versions':archived}
    Path(work, 'cross-chat-search.json').write_text(json.dumps({'failures':issues, **evidence},
                                                               ensure_ascii=False, indent=2))
    semantic = grade(RUBRIC, evidence, Path(work, 'cross-chat-judge'),
                     options.binary, options.home, options.catalog)
    return {'structured':'FAIL' if issues else 'PASS', 'semantic':semantic,
            'search_and_graph':'PASS' if not issues and semantic == 'PASS' else 'FAIL'}
