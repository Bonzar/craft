"""App-owned tool boundary for a continuing frozen source cycle."""
import json
from threading import Lock

from .frozen_source_envelope import FrozenObjection
from .model import ModelError


class ReadBroker:
    """Serialize disclosure and revocation, including retained callbacks."""
    def __init__(self, payload, *, allow_frozen_reads=False):
        self._payload = payload if allow_frozen_reads else None
        self._lock = Lock()

    def seal(self):
        with self._lock:
            self._payload = None

    def dispatch(self, message):
        ident = message.get('id')
        result = {'jsonrpc': '2.0', 'id': ident}
        with self._lock:
            if message.get('jsonrpc') == '2.0':
                if message.get('method') == 'tools/list':
                    return {**result, 'result': {'tools': [] if self._payload is None else [{
                        'name': 'frozen_capture', 'description': 'Read the already selected source.',
                        'inputSchema': {'type': 'object', 'properties': {},
                                        'additionalProperties': False}}]}}
                if (self._payload is not None and message.get('method') == 'tools/call'
                        and message.get('params') == {'name': 'frozen_capture', 'arguments': {}}):
                    return {**result, 'result': {'content': [{'type': 'text',
                            'text': self._payload.decode()}]}}
            return {**result, 'error': {'code': -32602, 'message': 'Tool not available'}}



class FrozenApplicationCycle:
    """Explicitly injected composition; no process, credentials or live flags.

    open_generator() / open_reviewer() return context managers yielding distinct
    sessions of an admitted inference-only transport. A session exposes
    turn(request, *, tools, dispatch). It must not provide any built-in tools.
    """
    def __init__(self, open_generator, open_reviewer):
        self._open_generator = open_generator
        self._open_reviewer = open_reviewer

    def __enter__(self):
        self._generator_context = self._open_generator()
        self._generator = self._generator_context.__enter__()
        self._reviewers = []
        return self

    def __exit__(self, *exc):
        if hasattr(self, '_broker'):
            self._broker.seal()
        return self._generator_context.__exit__(*exc)

    def construct(self, envelope):
        if hasattr(self, '_broker'):
            raise ModelError('frozen cycle can construct only once')
        self._envelope = envelope
        self._broker = ReadBroker(envelope.payload, allow_frozen_reads=True)
        try:
            return self._turn(self._generator, self._broker, {
                'operation': 'construct', 'snapshot': json.loads(envelope.payload),
                'snapshot_sha256': envelope.digest,
                'instruction': 'Construct source-supported durable thoughts. Return thoughts with text, '
                               'question and support_fragments, and needs_detail=null.'})
        finally:
            # Also revoke old dispatch references on failure. No reviewer call
            # or next generator turn can precede this transition.
            self._broker.seal()

    @staticmethod
    def _turn(session, broker, request):
        listing = broker.dispatch({'jsonrpc': '2.0', 'id': 0, 'method': 'tools/list'})
        return session.turn(request, tools=tuple(listing['result']['tools']), dispatch=broker.dispatch)

    def verify(self, envelope, offered):
        if envelope is not self._envelope:
            raise ModelError('review source changed after freeze')
        gate = ReadBroker(envelope.payload)
        gate.seal()
        with self._open_reviewer() as reviewer:
            if reviewer is self._generator or any(reviewer is prior for prior in self._reviewers):
                raise ModelError('frozen reviewer must use an independent session')
            self._reviewers.append(reviewer)
            feedback = self._turn(reviewer, gate, {
                'operation': 'verify', 'snapshot': json.loads(envelope.payload),
                'snapshot_sha256': envelope.digest, 'offered': offered,
                'instruction': 'Use only the supplied frozen source. Independently dispose each offered slot. '
                               'Every objection must cite a frozen support option and use unsupported_claim, '
                               'missing_meaning or scope_mismatch. Do not add external information.',
                'response': {'accepted': 'slot identifiers',
                             'objections': 'slot, option, reason for every nonaccepted slot'}})
        if type(feedback) is not dict or set(feedback) != {'accepted', 'objections'}:
            raise ModelError('missing explicit frozen reviewer disposition')
        approved, rejected = feedback['accepted'], feedback['objections']
        if type(approved) is not list or type(rejected) is not list or any(type(x) is not int for x in approved):
            raise ModelError('invalid frozen reviewer disposition')
        objections = []
        for item in rejected:
            if type(item) is not dict or set(item) != {'slot', 'option', 'reason'} or type(item['slot']) is not int:
                raise ModelError('invalid frozen reviewer objection')
            objections.append(FrozenObjection(**item))
        observed = approved + [row.slot for row in objections]
        if sorted(observed) != sorted(slot for slot, _ in offered):
            raise ModelError('frozen reviewer must dispose each offered slot exactly once')
        return objections

    def repair(self, digest, objections):
        if digest != self._envelope.digest:
            raise ModelError('repair source changed after freeze')
        body = self._turn(self._generator, self._broker, {
            'operation': 'repair', 'snapshot_sha256': digest,
            'objections': [{'slot': item.slot, 'option': item.option, 'reason': item.reason}
                           for item in objections]})
        if type(body) is not dict or set(body) != {str(item.slot) for item in objections}:
            raise ModelError('invalid repaired slot identifiers')
        return {int(slot): draft for slot, draft in body.items()}
