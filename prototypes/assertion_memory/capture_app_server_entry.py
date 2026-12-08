"""Operator-only assembly for the optional deferred App Server capture lane."""
import json
import logging
from datetime import datetime, timezone
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4


def configured_capture_cycle(config):
    """Preflight the pinned factory before accepting or claiming deferred captures."""
    if config.capture_app_server_session is None and not config.capture_app_server_roles:
        return None
    from .frozen_craft_runner import release_frozen_hook_trust, serve_cycle

    def required(name):
        value = os.environ.get(name)
        if not value:
            raise ValueError(f'App Server capture requires {name}')
        return value

    def path(name):
        value = Path(required(name))
        if not value.is_absolute() or value.resolve(strict=True) != value:
            raise ValueError(f'App Server capture requires a canonical absolute {name}')
        return value

    if config.capture_app_server_socket is not None:
        from .turn_source.external_cycle import external_capture_cycle

        def assemble(_work, stats):
            return external_capture_cycle(config.capture_app_server_socket,
                                          config.capture_app_server_workdir, stats,
                                          turn_timeout=config.timeout or 120)
    else:
        binary = path('ASSERTION_CAPTURE_APP_SERVER_BIN')
        catalog = path('ASSERTION_CAPTURE_APP_SERVER_CATALOG')
        home = path('CODEX_HOME')
        if not home.is_dir() or not os.access(binary, os.X_OK):
            raise ValueError('App Server capture requires an executable binary and existing profile')
        def assemble(work, stats):
            return serve_cycle(binary, home, work, stats, stock_catalog=catalog,
                               hook_trust=release_frozen_hook_trust())

    def factory(_context_id):
        from contextlib import contextmanager

        @contextmanager
        def opened():
            with TemporaryDirectory(prefix='base-frozen-capture-') as work:
                stats = {'operations': [], 'turn_ids': {}, 'tool_results': []}
                attempt_id = uuid4().hex
                from .app_server_transcript import start as start_transcript
                transcript = start_transcript(config.db, _context_id)
                from .serial_app_server_audit import start as start_serial_audit
                audit = start_serial_audit(config.db, _context_id)
                if audit is not None:
                    stats['serial_audit'] = audit
                if transcript is not None:
                    stats['visible_transcript'] = transcript
                    transcript.append('cycle_started','cycle','lifecycle')
                try:
                    with assemble(Path(work), stats) as cycle:
                        yield cycle
                except Exception:
                    failure = stats.get('first_native_failure')
                    if failure is not None:
                        from .native_failure_diagnostics import (
                            native_failure_log_record, stock_transport_log_record)
                        record = native_failure_log_record(failure)
                        if 'stock_transport' in failure:
                            record['stock_transport'] = stock_transport_log_record(
                                failure['stock_transport'])
                        record.update(attempt_id=attempt_id,
                                      time_utc=datetime.now(timezone.utc).isoformat(timespec='milliseconds'))
                        logging.getLogger(__name__).warning(
                            'Frozen capture failure: %s', json.dumps(record, separators=(',', ':')))
                    if transcript is not None:
                        transcript.append('cycle_failed','cycle','lifecycle')
                    raise
                else:
                    if transcript is not None:
                        transcript.append('cycle_completed','cycle','lifecycle')
                finally:
                    if transcript is not None:
                        transcript.save()
                    if audit is not None:
                        audit.save()
        return opened()

    from .model import ModelError
    try:
        with TemporaryDirectory(prefix='base-frozen-preflight-') as work:
            cycle = assemble(Path(work), {'operations': [], 'turn_ids': {}, 'tool_results': []})
            if not config.capture_app_server_roles:
                with cycle._open_generator():
                    pass
    except ModelError as error:
        raise ValueError('App Server capture preflight failed') from error
    return factory
