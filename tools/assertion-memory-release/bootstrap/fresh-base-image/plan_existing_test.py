"""Read-only planning for one-time commissioning of the already active TEST Base.

This module does not observe or stop services and cannot write a selector.
Only the existing provisioner may supply the locked observations below.
"""
from dataclasses import dataclass
from pathlib import PurePosixPath as Path
import re

ROOT=Path('/srv/assertion-release/test')
DATABASE=ROOT/'state/fictional.sqlite3'
OWNER_STATE=ROOT/'state/graph-state'
AUTHORITY=Path('/etc/assertion-release/test')
ORIGIN='https://d5dc14bhh6hba54q0i3p.hsvi2zuh.apigw.yandexcloud.net'
GRAPH='assertion-test-deploy-graph.service'
MCP='assertion-test-deploy-mcp.service'
PORTABLE='assertion-memory-portable-base.service'
RELEASE_NAME=re.compile(r'[a-f0-9]{40}-[a-f0-9]{64}')


@dataclass(frozen=True)
class Listener:
    port: int
    unit: str
    pid: int
    physical_release: Path


@dataclass(frozen=True)
class Baseline:
    physical_release: Path
    pid_starttimes: tuple[int, int]   # bound to listener order
    ports: tuple[Listener, Listener]
    lock_identity: tuple[int, int]
    db_identity: tuple[int, int]
    pending_activation: bool


def plan_transition(*, expected: Baseline, observed: Baseline, current_lock: tuple[int, int],
                    runtime: dict):
    """Return only fixed unit actions; caller owns both proof and execution.

    Expected must come from independent pre-approval, observed once under the
    existing TEST deploy lock. Dataclasses do not confer authority to run an
    action. An image installer or privileged writer is deliberately not added.
    """
    if (expected!=observed or type(observed) is not Baseline
            or observed.lock_identity!=current_lock or observed.pending_activation is not False):
        raise ValueError('existing TEST baseline or canonical lock changed')
    active=observed.physical_release
    if (type(active) is not Path or active.parent!=ROOT/'releases'
            or not RELEASE_NAME.fullmatch(active.name)
            or len(observed.ports)!=2 or
            tuple((x.port,x.unit,x.physical_release) for x in observed.ports)!=(
                (8891,GRAPH,active),(8893,MCP,active))
            or len({x.pid for x in observed.ports})!=2
            or any(type(x.pid) is not int or x.pid<=1 for x in observed.ports)
            or len(observed.pid_starttimes)!=2 or any(type(x) is not int or x<=0 for x in observed.pid_starttimes)
            or any(len(i)!=2 or any(type(x) is not int or x<=0 for x in i)
                   for i in (observed.lock_identity,observed.db_identity))):
        raise ValueError('unexpected existing TEST listener identity')
    private={'release_root':str(ROOT),'authority_directory':str(AUTHORITY),
             'database_path':str(DATABASE),'owner_state_directory':str(OWNER_STATE)}
    required={'stage':'test','state_directory':str(DATABASE.parent),'public_origin':ORIGIN,
              'browser_port':8891,'private_port':8893,'private_operations':private}
    if (type(runtime) is not dict or set(runtime)!=set(required)|{'service'}
            or any(runtime[k]!=v for k,v in required.items())
            or type(runtime['service']) is not dict or 'db' in runtime['service']):
        raise ValueError('portable TEST configuration changes canonical destinations')
    # Root provider must recheck old and new service identity before executing.
    # No legacy start action is exposed; interrupted transitions need reconciliation.
    return (('stop',GRAPH),('stop',MCP),('start',PORTABLE))


def prove_unified(*, predecessor: Baseline, observed: Baseline, current_lock: tuple[int, int]):
    active=predecessor.physical_release
    if (type(observed) is not Baseline or observed.lock_identity!=current_lock
            or current_lock!=predecessor.lock_identity
            or observed.physical_release!=active or observed.db_identity!=predecessor.db_identity
            or observed.pending_activation is not False
            or len(observed.ports)!=2
            or tuple((x.port,x.unit,x.physical_release) for x in observed.ports)!=(
                (8891,PORTABLE,active),(8893,PORTABLE,active))
            or not observed.ports[0].pid==observed.ports[1].pid
            or type(observed.ports[0].pid) is not int or observed.ports[0].pid<=1
            or len(observed.pid_starttimes)!=2
            or not observed.pid_starttimes[0]==observed.pid_starttimes[1]
            or type(observed.pid_starttimes[0]) is not int or observed.pid_starttimes[0]<=0
            or (observed.ports[0].pid,observed.pid_starttimes[0]) in
                {(x.pid,t) for x,t in zip(predecessor.ports,predecessor.pid_starttimes)}):
        raise ValueError('TEST portable listeners do not prove one new Base on the unchanged release and DB')
    return True
