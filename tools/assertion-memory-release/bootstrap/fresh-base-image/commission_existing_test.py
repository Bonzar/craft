"""One-time TEST commissioning port; this module has no privileged CLI.

The trusted existing-host operator must supply a held canonical lock and
authoritative observations. A JSON file, app archive or user input may not
construct that authority. There is no fallback to the old Graph.
"""
from copy import deepcopy
from dataclasses import dataclass
from pathlib import PurePosixPath
import re
from typing import ContextManager, Protocol

from plan_existing_test import Baseline, GRAPH, MCP, PORTABLE, plan_transition, prove_unified


@dataclass(frozen=True)
class Launcher:
    """Pre-admitted installed #446 launch source and effective unit identity."""
    source_sha256: str
    unit_sha256: str
    config_sha256: str

    def valid(self):
        return all(type(value) is str and re.fullmatch(r'[a-f0-9]{64}',value)
                   for value in (self.source_sha256,self.unit_sha256,self.config_sha256))


@dataclass(frozen=True)
class TestTarget:
    physical_release: PurePosixPath
    db_identity: tuple[int,int]
    lock_identity: tuple[int,int]
    pending_activation: bool


class ExistingTestOperator(Protocol):
    def hold_canonical_test_lock(self) -> ContextManager[tuple[int,int]]: ...
    def observe_test(self) -> Baseline: ...
    def portable_binding(self) -> tuple[Launcher,dict]: ...
    def stop_existing_test_graph(self) -> None: ...
    def stop_existing_test_mcp(self) -> None: ...
    def test_ports_released(self) -> bool: ...
    def observe_target(self) -> TestTarget: ...
    def start_installed_portable_base(self) -> None: ...
    def wait_for_unified_test(self) -> Baseline: ...


def commission(operator: ExistingTestOperator, *, approved: Baseline, approved_launcher: Launcher):
    """No partial success receipt; on failure observe/reconcile under operator policy."""
    if type(approved_launcher) is not Launcher or not approved_launcher.valid():
        raise ValueError('exact approved TEST launcher required')
    with operator.hold_canonical_test_lock() as lock:
        observed=operator.observe_test()
        binding,runtime=operator.portable_binding()
        runtime=deepcopy(runtime)
        if type(binding) is not Launcher or binding!=approved_launcher:
            raise ValueError('installed TEST portable launcher admission mismatch')
        actions=plan_transition(expected=approved,observed=observed,current_lock=lock,runtime=runtime)
        if actions!=(('stop',GRAPH),('stop',MCP),('start',PORTABLE)):
            raise ValueError('unexpected TEST commissioning plan')
        operator.stop_existing_test_graph()
        operator.stop_existing_test_mcp()
        if operator.test_ports_released() is not True:
            raise ValueError('old TEST listeners did not release both ports')
        if operator.portable_binding()!=(binding,runtime):
            raise ValueError('installed TEST portable launcher changed before start')
        target=operator.observe_target()
        if (type(target) is not TestTarget or target!=TestTarget(
                approved.physical_release, approved.db_identity, lock, False)
                or target.pending_activation is not False):
            raise ValueError('TEST release, database or lane lock changed before start')
        operator.start_installed_portable_base()
        successor=operator.wait_for_unified_test()
        prove_unified(predecessor=approved,observed=successor,current_lock=lock)
        return successor
