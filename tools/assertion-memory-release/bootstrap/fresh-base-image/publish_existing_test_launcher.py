"""Existing TEST static unit publication; no start, enable, or marker write."""
from typing import ContextManager, Protocol

from render_base_image import render
from stage_existing_test_launcher import NAMES, _validated

ROOT = '/srv/assertion-release/test'
CONFIG = '/etc/assertion-release/test'
UNIT = 'assertion-memory-portable-base.service'
MARKER = CONFIG + '/portable-base-commissioned-v1.json'


def static_unit(spec, *, service_uid):
    if (spec.get('root'), spec.get('dependencies'), spec.get('browser_port'),
            spec.get('uid')) != (ROOT, CONFIG, 8891, service_uid):
        raise ValueError('not the admitted existing TEST scope')
    rendered = render(spec)[UNIT]
    # No target dependency and absent existing #446 binding means systemd
    # cannot run the command or open EnvironmentFile in this phase.
    unit, separator, _ = rendered.partition('\n[Install]\n')
    if not separator:
        raise ValueError('unexpected #446 renderer layout')
    return unit.replace('[Unit]\n', f'[Unit]\nConditionPathExists={MARKER}\n', 1)


class TestUnitPublisher(Protocol):
    """Methods must be supplied by the trusted host provider, never CI."""
    def hold_canonical_test_lock(self) -> ContextManager[tuple[int, int]]: ...
    def attest_existing_test(self) -> tuple[int, int]: ...
    def test_service_uid(self) -> int: ...
    def read_exact_staged_files(self) -> dict: ...
    def marker_absent(self) -> bool: ...
    # None means absence; unsafe metadata, symlink, or any drop-in raises.
    def read_fixed_unit(self) -> bytes | None: ...
    # The provider verifies inactive, MainPID=0, and no pending unit job.
    # If loaded, it also verifies the exact trusted fragment and no drop-ins.
    def attest_manager_inactive(self, data: bytes) -> str: ...
    def publish_fixed_static_unit(self, data: bytes) -> None: ...
    def reload_test_user_manager(self) -> None: ...


def publish(operator: TestUnitPublisher, spec, *, approved_lock, reviewed_sha256):
    data = static_unit(spec, service_uid=operator.test_service_uid()).encode()
    with operator.hold_canonical_test_lock() as held:
        def verify_lane():
            if held != approved_lock or operator.attest_existing_test() != held:
                raise ValueError('canonical TEST deploy.lock mismatch')
            if operator.marker_absent() is not True:
                raise ValueError('commissioning marker must be absent')

        verify_lane()
        staged = dict(_validated(operator.read_exact_staged_files(), dict(reviewed_sha256)))
        declaration = render(spec)['portable-base-image.json'].encode()
        if staged[NAMES[1]] != declaration or staged[NAMES[2]] != data:
            raise ValueError('staged TEST declaration or unit differs from admitted scope')

        installed = operator.read_fixed_unit()
        loaded = operator.attest_manager_inactive(data)
        if (installed not in (None, data) or loaded not in ('not-found', 'loaded')
                or (loaded == 'loaded' and installed is None)):
            raise ValueError('unexpected installed TEST unit')
        verify_lane()
        if installed is None:
            # The provider must publish exclusively (no replacement), durable
            # before acknowledgement; an interrupted publisher may leave the
            # exact complete file but never publish partial contents.
            operator.publish_fixed_static_unit(data)
        if operator.read_fixed_unit() != data:
            raise ValueError('fixed TEST unit not published exactly')
        verify_lane()
        if loaded == 'not-found':
            operator.reload_test_user_manager()
        verify_lane()
        if (operator.read_fixed_unit() != data
                or operator.attest_manager_inactive(data) != 'loaded'):
            raise ValueError('fixed TEST unit not loaded and inactive')
        verify_lane()
