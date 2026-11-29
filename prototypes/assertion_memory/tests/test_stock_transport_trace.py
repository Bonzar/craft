from io import BytesIO
import json
import unittest

from ..frozen_craft_runner import (
    TRACE_COUNT_LIMIT, TRACE_LINE_LIMIT, TRACE_TARGET, collect_transport_trace,
)


class StockTransportTraceTest(unittest.TestCase):
    def test_reads_only_pinned_events_and_typed_fields(self):
        def event(name, *, target=TRACE_TARGET, level='INFO', **fields):
            return json.dumps({'target': target, 'level': level, 'fields': {
                'event.name': name, 'message': 'mock-secret-status-401', **fields,
            }}).encode() + b'\n'

        http_event = event('codex.api_request', endpoint='/responses',
                           **{'http.response.status_code': 200})
        connect = event('codex.websocket_connect', **{'http.response.status_code': 101})
        key = ('connect', 'ws', 'http_status', 101)
        counts = {key: TRACE_COUNT_LIMIT - 1}
        collect_transport_trace(BytesIO(b''.join([
            connect, connect, http_event,
            event('codex.websocket_request', **{'http.response.status_code': 401}),
            event('codex.websocket_request', success='true'),
            event('codex.websocket_request', success='false'),
            event('codex.websocket_request', success=True),
            event('codex.api_request', endpoint='/responses',
                  **{'http.response.status_code': '401'}),
            event('codex.startup_phase', **{'startup.phase': 'startup_prewarm_total',
                                          'startup.status': 'ready'}),
            event('unrecognized', **{'http.response.status_code': 401}),
            event('codex.api_request', endpoint='/models', **{'http.response.status_code': 401}),
            event('codex.websocket_connect', target='spoof'),
            event('codex.websocket_connect', level='WARN'),
            b'fake status=403\n',
            b'x' * (TRACE_LINE_LIMIT + 2) + http_event,
        ])), counts)
        self.assertEqual(counts, {
            key: TRACE_COUNT_LIMIT,
            ('request', 'http', 'http_status', 200): 1,
            ('request', 'ws', 'ws_send', 'unknown'): 2,
            ('request', 'ws', 'ws_send', 'sent'): 1,
            ('request', 'ws', 'ws_send', 'failed'): 1,
            ('request', 'http', 'unknown', None): 1,
            ('prewarm', 'unknown', 'startup', 'ready'): 1,
        })
