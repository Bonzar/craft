"""Wire-only proof that every approved source claim has an exact primary option."""
from unicodedata import category, normalize

from .model import ModelError

INSTRUCTION = (
    ' For each accepted source draft, list every independent assertion, including one inside '
    'a dependent clause, in source_claims. Copy the contiguous output_quote for each in reading order, '
    'covering the entire thought except punctuation and spacing. For each output quote identify one '
    'selected role=source option and copy the literal primary_quote that actually asserts it. '
    'Any context_options are selected supplementary evidence solely for a referent or qualification, '
    'never the primary assertion. If an older observation comes only from context, object with '
    'scope_mismatch rather than approving it. Return no source_claims entry for objected slots. '
)

_SCHEMA_CLAIM = {
    'type': 'object', 'additionalProperties': False,
    'properties': {
        'output_quote': {'type':'string'}, 'primary_option': {'type':'integer'},
        'primary_quote': {'type':'string'},
        'context_options': {'type':'array','items':{'type':'integer'}},
    },
    'required': ['output_quote','primary_option','primary_quote','context_options'],
}
SCHEMA = {'type': 'array', 'items': {
    'type': 'object', 'additionalProperties': False,
    'properties': {'slot': {'type':'integer'}, 'claims': {'type':'array','items':_SCHEMA_CLAIM}},
    'required': ['slot','claims'],
}}


def _canonical(text):
    return ' '.join(normalize('NFC', text).split())


def _ignorable(text):
    return all(c.isspace() or category(c).startswith('P') for c in text)


def verify_source_claims(receipts, snapshot, approved, offered):
    if type(receipts) is not list:
        raise ModelError('invalid source claim receipt cardinality')
    options = {}
    for records in snapshot.get('slots', {}).values():
        for row in records:
            for frag in row.get('fragments', ()):
                key = frag['option']
                if key in options:
                    raise ModelError('ambiguous source claim receipt option')
                options[key] = (row.get('role'), _canonical(frag['text']))
    drafts = dict(offered)
    by_slot = {}
    for entry in receipts:
        if type(entry) is not dict or type(entry.get('slot')) is not int or entry['slot'] not in approved:
            raise ModelError('unbound source claim slot')
        by_slot.setdefault(entry['slot'], []).append(entry)
    rejected = []
    for slot in approved:
        entries = by_slot.get(slot, ())
        try:
            if len(entries) != 1 or set(entries[0]) != {'slot','claims'}:
                raise ModelError('invalid source claim receipt cardinality')
            claims = entries[0]['claims']
            if type(claims) is not list or not claims:
                raise ModelError('unbound source claim slot')
            _verify_slot(claims, drafts[slot], options)
        except ModelError:
            option = next((key for key in drafts[slot]['support_fragments']
                           if key in options and options[key][0] == 'source'), None)
            if option is None:
                raise ModelError('unbound source claim repair')
            rejected.append((slot, option))
    return rejected


def _verify_slot(claims, draft, options):
    selected = set(draft['support_fragments'])
    text, cursor = _canonical(draft['text']), 0
    for claim in claims:
        if type(claim) is not dict or set(claim) != set(_SCHEMA_CLAIM['required']):
            raise ModelError('invalid source claim binding')
        output, primary, quote, context = (claim[k] for k in _SCHEMA_CLAIM['required'])
        if (type(output) is not str or type(quote) is not str or type(primary) is not int
                or primary not in selected or primary not in options or options[primary][0] != 'source'
                or type(context) is not list or any(type(c) is not int or c not in selected or c not in options
                    or options[c][0] != 'context' for c in context) or len(set(context)) != len(context)):
            raise ModelError('source claim lacks selected primary evidence')
        output, quote = _canonical(output), _canonical(quote)
        if not output or _ignorable(output) or not quote or _ignorable(quote) or quote not in options[primary][1]:
            raise ModelError('source claim quotation is not grounded')
        start = text.find(output, cursor)
        if start < 0 or not _ignorable(text[cursor:start]):
            raise ModelError('source claim receipt does not cover emitted prose')
        cursor = start + len(output)
    if not _ignorable(text[cursor:]):
        raise ModelError('source claim receipt does not cover emitted prose')
