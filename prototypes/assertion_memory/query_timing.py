"""Low-cardinality, payload-free query timing events for a service journal."""
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
import json
import os
import re
import sqlite3
from time import monotonic

from . import genai_traces, query_log_export

_CONTEXT = ContextVar('query_timing', default={})
_TRANSPORT = ContextVar('query_transport_trace', default=None)
_ANSWER_CHECKPOINT = ContextVar('answer_checkpoint', default=None)
_ANSWER_PHASES = frozenset(('post_bind_reuse', 'post_bind_target', 'post_bind_finalize',
                            'commit_version_guard', 'commit_reuse', 'commit_publish', 'commit_links_or_finish',
                            'target_review_turn', 'target_review_response'))
_FAILURE_CATEGORIES = frozenset(('contract', 'storage', 'connection', 'invalid_state', 'invariant', 'unexpected'))
_ID = re.compile(r'(?:[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\Z')
STAGES = frozenset(('submission', 'ready_probe', 'queue_wait', 'job_total', 'result_persist',
    'query_total', 'release_lease', 'service_setup', 'snapshot', 'search', 'raw_search',
    'answer', 'answer_payload', 'diagnostics', 'usage_accounting', 'provider_attempt',
    'provider_setup', 'provider_cli', 'provider_network_wait', 'provider_response_read',
    'provider_decode', 'provider_retry_signal', 'trace_request_write', 'trace_response_write',
    'navigation', 'draft_generation', 'readiness_check', 'answer_verification', 'other_model',
    'gap_search', 'answer_neighborhood', 'model_contract_validation', 'query_outcome',
    'vm_http_submission', 'query_response_wait', 'answer_persist', 'answer_check_write',
    'model_step_replay', 'ready_result_persist', 'sufficiency', 'relation_neighborhood', 'relation_frontier',
    'capture_verify_json', 'capture_verify_contract', 'capture_verify_contract_retry', 'capture_bind_verdict', 'capture_bind_drafts', 'capture_repair',
    'capture_formulator_provider', 'capture_formulator_contract', 'capture_formulator_validate', 'capture_enqueue', 'capture_publication'))
# Journal-only measurements gain one OTLP record here. Ordinary timing.span
# already exports independently; do not add its stages to this set.
_MEASURED = frozenset(('submission', 'ready_probe', 'queue_wait', 'result_persist',
    'query_response_wait', 'model_step_replay', 'ready_result_persist', 'vm_http_submission'))
_STATUSES = frozenset(('start', 'ok', 'failed', 'timeout', 'interrupted', 'partial', 'ready',
    'queued', 'reused', 'miss', 'unavailable', 'connection_signal', 'retry_signal'))
_MODEL_STAGES = {'Navigate thought graph': 'navigation', 'Construct thought': 'draft_generation',
    'Check ready thought': 'readiness_check', 'Verify thought': 'answer_verification'}


def model_stage(name):
    return _MODEL_STAGES.get(name, 'other_model')


@contextmanager
def bind(*, trace_id=None, run_id=None, call_id=None, model_phase=None):
    previous = _CONTEXT.get()
    fields = dict(previous)
    for key, value in (('trace_id', trace_id), ('run_id', run_id), ('call_id', call_id)):
        if isinstance(value, str) and _ID.fullmatch(value):
            fields[key] = value
    if model_phase in (*_MODEL_STAGES.values(), 'other_model'):
        fields['model_phase'] = model_phase
    token = _CONTEXT.set(fields)
    try:
        yield
    finally:
        _CONTEXT.reset(token)


@contextmanager
def transport_trace():
    """An internal request-local receipt for the relay, never in tool output."""
    capture = []
    token = _TRANSPORT.set(capture)
    try:
        yield capture
    finally:
        _TRANSPORT.reset(token)


def capture_transport_trace(trace_id):
    capture = _TRANSPORT.get()
    if capture is not None and not capture and isinstance(trace_id, str) and _ID.fullmatch(trace_id):
        capture.append(trace_id)


def current_trace_id():
    return _CONTEXT.get().get('trace_id')


def active():
    return 'trace_id' in _CONTEXT.get()


def elapsed(started):
    return max(0, round((monotonic() - started) * 1000))


def _write_line(line):
    os.write(2, line)


def emit(stage, status, duration_ms=None, *, signal_count=None, _failure=None):
    context = _CONTEXT.get()
    if 'trace_id' not in context or stage not in STAGES or status not in _STATUSES:
        return
    if stage == 'query_outcome':
        genai_traces.outcome(status)
    elif stage == 'provider_retry_signal':
        genai_traces.provider_signal(status, signal_count)
    if stage in _MEASURED:
        genai_traces.measured(stage, context, status, duration_ms,
                              retry_count=signal_count if stage == 'result_persist' else None)
    event = {'event': 'memory_query_timing', 'schema_version': 1, **context, 'stage': stage, 'status': status}
    if type(duration_ms) is int and 0 <= duration_ms < 2**53:
        event['duration_ms'] = duration_ms
    if type(signal_count) is int and 0 < signal_count < 2**31:
        event['signal_count'] = signal_count
    if (stage == 'answer' and status == 'failed' and _failure
            and _failure[0] in _ANSWER_PHASES and _failure[1] in _FAILURE_CATEGORIES):
        event['failure_phase'], event['failure_category'] = _failure
    query_log_export.record(event)
    # One bounded newline-terminated write to the journal stream; never log arbitrary user
    # strings, exceptions, stdout/stderr, paths, caller IDs, or contents of the query.
    try:
        _write_line((json.dumps(event, separators=(',', ':')) + '\n').encode('ascii'))
    except OSError:
        pass  # Telemetry is best effort and must not turn a valid result into a failure.


def begin_otel(stage, *, queue_wait_ms=None):
    return genai_traces.begin(stage, _CONTEXT.get(), queue_wait_ms=queue_wait_ms,
                              backdate_ms=queue_wait_ms or 0)


def answer_checkpoint(phase):
    # Only the existing timed answer can opt in; no change to other worker paths.
    if _ANSWER_CHECKPOINT.get() is not None and phase in _ANSWER_PHASES:
        _ANSWER_CHECKPOINT.set(phase)


@contextmanager
def answer_target_review():
    previous = _ANSWER_CHECKPOINT.get()
    if previous not in ('post_bind_reuse', 'post_bind_target'):
        yield
        return
    token = _ANSWER_CHECKPOINT.set('target_review_turn')
    try:
        yield
    except BaseException:
        # Keep the failing sub-phase until the surrounding answer span emits.
        raise
    else:
        _ANSWER_CHECKPOINT.reset(token)


def target_review_response():
    if _ANSWER_CHECKPOINT.get() == 'target_review_turn':
        _ANSWER_CHECKPOINT.set('target_review_response')


def _failure_category(error):
    from .model import ModelError
    # Exact known types only; subclass/module names and messages are never emitted.
    cls = type(error)
    if cls is ModelError:
        return 'contract'
    if cls in (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.ProgrammingError,
               sqlite3.DatabaseError):
        return 'storage'
    if cls in (ConnectionError, ConnectionRefusedError, ConnectionResetError, BrokenPipeError):
        return 'connection'
    if cls in (KeyError, IndexError, AttributeError, TypeError, ValueError):
        return 'invalid_state'
    if cls is AssertionError:
        return 'invariant'
    return 'unexpected'


@contextmanager
def span(stage, *, start=False):
    if not active():
        yield
        return
    begun = monotonic()
    otel = begin_otel(stage)
    status = 'ok'
    failure = None
    checkpoint = _ANSWER_CHECKPOINT.set('') if stage == 'answer' else None
    if start:
        emit(stage, 'start')
    try:
        yield
    except TimeoutError:
        status = 'timeout'
        raise
    except BaseException as error:
        # Compare a type's name locally, never put it in the journal.
        name = type(error).__name__
        status = ('timeout' if name == 'TimeoutExpired' else 'interrupted'
                  if name in ('CancelledError', 'ProcessingCancelled', 'KeyboardInterrupt')
                  else 'unavailable' if name == 'ModelProviderUnavailable'
                  else 'partial' if name == 'PartialMemoryAnswer'
                  else 'miss' if name == 'SemanticUnavailable' else 'failed')
        if checkpoint is not None and status == 'failed' and isinstance(error, Exception):
            phase = _ANSWER_CHECKPOINT.get()
            if phase in _ANSWER_PHASES and name != 'ThoughtConflict':
                failure = phase, _failure_category(error)
        raise
    finally:
        if checkpoint is not None:
            _ANSWER_CHECKPOINT.reset(checkpoint)
        genai_traces.end(otel, status)
        emit(stage, status, elapsed(begun), _failure=failure)


def timed(stage):
    """Wrap a synchronous phase without timing unrelated background operations."""
    def decorator(function):
        @wraps(function)
        def wrapped(*args, **kwargs):
            if not active():
                return function(*args, **kwargs)
            with span(stage):
                return function(*args, **kwargs)
        return wrapped
    return decorator
