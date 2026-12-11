"""Optional neutral operations on the existing release-managed loopback listener."""
from __future__ import annotations

import importlib
import os
from pathlib import Path
import pwd
import sys

SCOPES = {
    'assertion-test-deploy': ('test','test'),
    'assertion-production-deploy': ('prod','production'),
}


def configured_neutral_factory(config_path, legacy_token):
    selected=SCOPES.get(pwd.getpwuid(os.getuid()).pw_name)
    if selected is None:
        return None
    stage,scope=selected
    root=Path('/srv/assertion-release')/scope
    config=Path(config_path)
    if config.parent!=root/'state' or config.resolve(strict=True)!=config:
        return None
    protected=Path('/etc/assertion-release')/scope
    marker=protected/'private-operations.json'
    if not marker.exists() and not marker.is_symlink():
        return None
    return _factory(stage,root,protected,legacy_token)


def _factory(stage,root,protected,legacy_token,**options):
    directory=Path(__file__).resolve().parents[2]/'tools/assertion-memory-hosted-mcp'
    expected=directory/'private_host.py'
    if not expected.is_file() or expected.is_symlink():
        raise ValueError('Private operation binding has no verified release launcher')
    sys.path.insert(0,str(directory))
    for name in ('private_host','compile_functional_release','policy','vm_relay'):
        module=importlib.import_module(name)
        if Path(module.__file__).resolve()!=directory/(name+'.py'):
            raise ValueError('Wrong private operation source identity')
    return sys.modules['private_host'].factory(stage,root,protected,legacy_token,**options)

def oci_factory(stage, database, legacy_token, artifact, scoped_tokens):
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    return _factory(stage, root, None, legacy_token, portable_database=database,
                    expected_artifact=artifact, oci_sites_tokens=scoped_tokens, oci=True)


def portable_neutral_factory(stage,root,protected,database,legacy_token,*,artifact):
    """Explicit destinations only; private_host retains release and key admission."""
    import stat
    if stage not in ('test','prod'):
        raise ValueError('Invalid private operations scope')
    for path in (root,protected):
        if not path.is_absolute() or path.resolve(strict=True)!=path:
            raise ValueError('Noncanonical private operations destination')
    # The injected path cannot stand in for a new authority. Its root-managed
    # selector and custody checks must still pass the existing factory.
    info=protected.stat()
    if info.st_uid!=0 or info.st_mode&0o022 or not stat.S_ISDIR(info.st_mode):
        raise ValueError('Untrusted private operations authority directory')
    return _factory(stage,root,protected,legacy_token,portable_database=database,expected_artifact=artifact)
