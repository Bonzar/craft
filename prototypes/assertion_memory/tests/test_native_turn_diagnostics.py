import json
import os
import selectors
from types import SimpleNamespace
import unittest

from ..frozen_craft_runner import NativeSession, _native_wire
from ..model import ProcessingCancelled, processing_cancellation
from ..turn_source.capture_repair import RepairProviderUncertain

SECRET = 'fake-secret-401-https://private.invalid/token'
THREAD, TURN = 'diagnostic-thread-private', 'diagnostic-turn-private'


def error_frame(category, *, thread=THREAD, turn=TURN, retry=True, detail=SECRET):
    return ('error', {'threadId': thread, 'turnId': turn, 'willRetry': retry,
                      'error': {'codexErrorInfo': category, 'message': SECRET,
                                'additionalDetails': detail}})


def completion(turn=TURN):
    return ('turn/completed', {'threadId': THREAD, 'turn': {
        'id': turn, 'status': 'failed', 'error': {'codexErrorInfo': 'other', 'message': SECRET}}})


class NativeTurnDiagnosticsTest(unittest.TestCase):
    def test_live_transport_has_no_process_age_deadline_and_keeps_cancellation(self):
        wire = _native_wire(['/usr/bin/false'])
        self.assertIsNone(wire.deadline)
        self.assertIsNone(wire.seconds)
        read_fd, write_fd = os.pipe()
        try:
            with processing_cancellation(lambda: True):
                with self.assertRaises(ProcessingCancelled):
                    wire._wait(read_fd, selectors.EVENT_READ)
        finally:
            os.close(read_fd)
            os.close(write_fd)

    def run_frames(self, events, *, fallback=False):
        wire = SimpleNamespace(
            process=SimpleNamespace(poll=lambda: None), _notification=lambda _: None,
            call=lambda *_: {'turn': {'id': TURN}}, events=lambda: iter(events))
        stats = {'operations': [], 'turn_ids': {THREAD: []}, 'tool_results': []}
        session = NativeSession(wire, THREAD, stats, 'generator')
        with self.assertRaises(RepairProviderUncertain):
            session.turn({'operation': 'construct'}, tools=(), dispatch=lambda _: self.fail('unexpected tool'))
        serialized = json.dumps({key: stats.get(key, []) for key in ('turn_error_counts', 'failures')})
        for secret in (SECRET, THREAD, TURN, 'private.invalid'):
            self.assertNotIn(secret, serialized)
        self.assertIs(stats.get('ws_to_https_observed', False), fallback)
        return stats.get('turn_error_counts', [])

    def test_counts_owned_errors_and_only_validated_structured_fields(self):
        disconnect = {'responseStreamDisconnected': {'httpStatusCode': 503}}
        records = self.run_frames([
            error_frame('unauthorized', thread='foreign-thread'),
            error_frame('unauthorized', turn='foreign-turn'),
            error_frame(disconnect), error_frame(disconnect),
            error_frame({'httpConnectionFailed': {'httpStatusCode': 401}}, retry=False),
            error_frame(SECRET, retry=SECRET),
            error_frame({'httpConnectionFailed': {'httpStatusCode': 600}}, retry=False),
            error_frame({'httpConnectionFailed': {'httpStatusCode': True}}, retry=False),
            error_frame({'httpConnectionFailed': {'httpStatusCode': 99}}, retry=False),
            completion(),
        ])
        self.assertEqual(records, [
            {'event': 'error', 'category': 'responseStreamDisconnected', 'httpStatusCode': 503,
             'willRetry': True, 'detailClass': 'unknown', 'count': 2},
            {'event': 'error', 'category': 'httpConnectionFailed', 'httpStatusCode': 401,
             'willRetry': False, 'count': 1},
            {'event': 'error', 'category': 'unclassified', 'httpStatusCode': None,
             'willRetry': None, 'count': 1},
            {'event': 'error', 'category': 'httpConnectionFailed', 'httpStatusCode': None,
             'willRetry': False, 'count': 3},
            {'event': 'turn/completed', 'category': 'other', 'httpStatusCode': None,
             'willRetry': None, 'count': 1},
        ])

    def test_only_fixed_timeout_display_classifies_an_owned_retry(self):
        disconnect = {'responseStreamDisconnected': {'httpStatusCode': None}}
        timeout = 'request timed out'
        records = self.run_frames([
            error_frame(disconnect, detail=timeout),
            error_frame(disconnect, detail=timeout),
            error_frame(disconnect, detail=timeout, thread='foreign-thread'),
            error_frame(disconnect, detail=timeout, turn='foreign-turn'),
            error_frame(disconnect, detail=timeout, retry=False),
            error_frame(disconnect, detail=timeout, retry=1),
            error_frame(disconnect, detail=json.dumps({'status': 401, 'message': timeout})),
            error_frame(disconnect, detail='stream disconnected before completion: ' + timeout),
            error_frame(disconnect, detail='stream disconnected before completion: idle timeout waiting for SSE'),
            error_frame(disconnect, detail='stream disconnected before completion: stream closed before response.completed'),
            error_frame(disconnect, detail='request timed out ' + SECRET),
            error_frame(disconnect, detail={'message': timeout}),
            error_frame(disconnect, detail=None),
            completion(),
        ])
        self.assertEqual(
            [(row['detailClass'], row['httpStatusCode'], row['count'])
             for row in records if 'detailClass' in row],
            [('request_timeout', None, 2), ('unknown', None, 7)],
        )
        serialized = json.dumps(records)
        for text in (timeout, 'response.completed', 'waiting for SSE', '401'):
            self.assertNotIn(text, serialized)

    def test_observes_only_the_pinned_warning_for_the_owned_thread(self):
        marker = 'Falling back from WebSockets to HTTPS transport. '
        unrelated = [
            ('warning', {'threadId': 'foreign', 'message': marker + SECRET}),
            ('warning', {'message': marker + SECRET}),
            ('warning', {'threadId': THREAD, 'message': SECRET + marker}),
            ('error', {'threadId': THREAD, 'turnId': TURN,
                       'error': {'message': marker + SECRET}}),
        ]
        self.run_frames([*unrelated, completion()])
        self.run_frames([
            *unrelated, ('warning', {'threadId': THREAD, 'message': marker + SECRET}),
            completion(),
        ], fallback=True)

    def test_foreign_completion_is_rejected_without_counting_its_error(self):
        self.assertEqual(self.run_frames([completion('foreign-turn')]), [])
