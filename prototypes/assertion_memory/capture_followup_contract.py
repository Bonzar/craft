"""Transport-independent validation for questions owned by finalized thought slots."""

from .model import ModelError


def _object(**properties):
    return {'type': 'object', 'properties': properties, 'required': list(properties),
            'additionalProperties': False}


def _array(items):
    return {'type': 'array', 'items': items}


_TEXT = {'type': 'string'}
_SLOT = {'type': 'integer'}
QUESTION_SCHEMA = _object(groups=_array(_object(
    slot=_SLOT, questions=_array(_object(question=_TEXT, basis=_TEXT)))))
_ACTIONS = ('drop', 'replace', 'add')
_REASONS = ('unsupported_premise', 'duplicate', 'generic', 'missing_meaning', 'clarify')
REVIEW_SCHEMA = _object(edits=_array(_object(
    slot=_SLOT, index={'type': ['integer', 'null']},
    action={'type': 'string', 'enum': list(_ACTIONS)},
    question={'type': ['string', 'null']}, basis={'type': ['string', 'null']},
    reason={'type': 'string', 'enum': list(_REASONS)})))


def _list(body, field):
    if type(body) is not dict or set(body) != {field} or type(body[field]) is not list:
        raise ModelError('Invalid follow-up envelope')
    return body[field]


def _slot(entry, shape, known):
    if type(entry) is not dict or set(entry) != set(shape):
        raise ModelError('Invalid follow-up slot')
    slot = entry['slot']
    if type(slot) is not int or slot not in known:
        raise ModelError('Follow-up slot does not refer to a finalized thought')
    return slot


def validate_questions(body, thoughts):
    known = dict(enumerate(thoughts))
    groups = {}
    for item in _list(body, 'groups'):
        slot = _slot(item, ('slot', 'questions'), known)
        if slot in groups or type(item['questions']) is not list:
            raise ModelError('Expected exactly one question group per finalized thought')
        questions = []
        for q in item['questions']:
            if type(q) is not dict or set(q) != {'question', 'basis'}:
                raise ModelError('Invalid follow-up question')
            question, basis = q['question'], q['basis']
            if (type(question) is not str or not question.strip() or len(question) > 8000
                    or type(basis) is not str or not basis.strip() or basis not in known[slot]):
                raise ModelError('Follow-up question lacks a literal basis in its finalized thought')
            question = question.strip()
            if question == known[slot]:
                raise ModelError('A finalized thought is not a follow-up question')
            questions.append({'question': question, 'basis': basis})
        groups[slot] = questions
    if groups.keys() != known.keys():
        raise ModelError('Missing finalized thought question group')
    return [{'slot': slot, 'questions': groups[slot]} for slot in known]


def apply_edits(initial, body, thoughts):
    """Apply review edits exactly once. Non-addressed questions remain untouched."""
    known = dict(enumerate(thoughts))
    questions = {g['slot']: list(g['questions'])
                 for g in validate_questions({'groups': initial}, thoughts)}
    seen, additions = set(), []
    fields = ('slot', 'index', 'action', 'question', 'basis', 'reason')
    for edit in _list(body, 'edits'):
        slot = _slot(edit, fields, known)
        index, action, reason = edit['index'], edit['action'], edit['reason']
        if action not in _ACTIONS or reason not in _REASONS:
            raise ModelError('Invalid follow-up edit action or reason')
        if action == 'drop':
            if (edit['question'] is not None or edit['basis'] is not None
                    or reason not in ('unsupported_premise', 'duplicate', 'generic')):
                raise ModelError('Follow-up deletion must identify an unsupported or redundant question')
            value = None
        else:
            value = {'question': edit['question'], 'basis': edit['basis']}
        if action == 'add':
            if index is not None:
                raise ModelError('Follow-up addition must not have an index')
            additions.append((slot, value))
            continue
        if type(index) is not int or not 0 <= index < len(questions[slot]) or (slot, index) in seen:
            raise ModelError('Follow-up edit must address one original question once')
        seen.add((slot, index))
        questions[slot][index] = value
    for slot, q in additions:
        questions[slot].append(q)
    groups = [{'slot': slot, 'questions': [q for q in questions[slot] if q is not None]} for slot in known]
    return validate_questions({'groups': groups}, thoughts)
