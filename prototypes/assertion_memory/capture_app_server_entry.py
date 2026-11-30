"""Operator-only assembly for the optional deferred App Server capture lane."""
import logging
import os
from pathlib import Path
from tempfile import TemporaryDirectory


def configured_capture_cycle(config):
    """Preflight the pinned factory before accepting or claiming deferred captures."""
    if config.capture_app_server_session is None and not config.capture_app_server_roles:
        return None
    from .frozen_craft_runner import serve_cycle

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

    binary = path('ASSERTION_CAPTURE_APP_SERVER_BIN')
    catalog = path('ASSERTION_CAPTURE_APP_SERVER_CATALOG')
    home = path('CODEX_HOME')
    if not home.is_dir() or not os.access(binary, os.X_OK):
        raise ValueError('App Server capture requires an executable binary and existing profile')
    trust = (required('ASSERTION_CAPTURE_APP_SERVER_HOOK_KEY'),
             required('ASSERTION_CAPTURE_APP_SERVER_HOOK_HASH'))

    def assemble(work, stats):
        return serve_cycle(binary, home, work, stats, stock_catalog=catalog, hook_trust=trust)

    def factory(_context_id):
        from contextlib import contextmanager

        @contextmanager
        def opened():
            with TemporaryDirectory(prefix='base-frozen-capture-') as work:
                stats = {'operations': [], 'turn_ids': {}, 'tool_results': []}
                try:
                    with assemble(Path(work), stats) as cycle:
                        yield cycle
                except Exception:
                    failures = stats.get('failures', ())
                    if failures:
                        # The runner classifies provider input before adding it to these counters.
                        # Never emit the exception text, turn IDs, or tool results.
                        logging.getLogger(__name__).warning(
                            'Frozen capture failure: cause=%s cycle_provider_errors=%s cycle_ws_to_https=%s',
                            failures[0], stats.get('turn_error_counts', [])[:16],
                            'observed' if stats.get('ws_to_https_observed') is True else 'unknown')
                    raise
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
