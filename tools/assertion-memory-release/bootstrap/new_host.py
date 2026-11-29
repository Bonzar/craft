"""First managed install: materialize reviewed templates and use the existing native transaction."""
import os
from pathlib import Path

from deployment_templates import render
from release_core import sync_dir
from update_pair import update, durable_write


def provision(spec, admitted, *, inputs, supervisor, provisioner):
    """Provisioner's fixed target consumes declarations under its existing authority.

    provisioner.install_pair_templates(files) takes only the three fixed names
    from render(), validates the exact dedicated canonical TLS server ownership
    and installs its include plus the one fixed supervisor. This is not a
    shell or generic path-write interface; actual control binding is external.
    """
    files=render(spec)
    if type(files) is not dict or set(files)!={
            'assertion-memory-pair.service','assertion-memory-pair-locations.conf','ingress-targets.json'}:
        raise ValueError('unexpected fresh-host template set')
    root=Path(spec['pair_root'])
    if root.parent.resolve(strict=True)!=root.parent or os.path.lexists(root):
        raise ValueError('new host install refuses a previously enabled lane')
    root.mkdir(mode=0o700)
    (root/'releases').mkdir(mode=0o700)
    durable_write(root/'deploy.lock',b'')
    (root/'deploy.lock').chmod(0o600)
    sync_dir(root)
    sync_dir(root.parent)
    # Stage/install the declaration via the trusted host provisioner, never
    # directly from an application archive, and never expose port 8893/8903.
    provisioner.install_pair_templates(files)
    return update(root,admitted,inputs=inputs,supervisor=supervisor)
