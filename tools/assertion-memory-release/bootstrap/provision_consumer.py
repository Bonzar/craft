"""Fresh-machine consumer for pre-provisioned fixed unit and HTTPS include paths."""
import os
from pathlib import Path
import pwd
import stat
from tempfile import TemporaryDirectory

from deployment_templates import render
from new_host import provision
from release_core import sync_dir
from update_pair import durable_write

NAMES = frozenset(('assertion-memory-pair.service',
                  'assertion-memory-pair-locations.conf','ingress-targets.json'))
DIRECTORY = 'assertion-memory-pair-v1'


class Provisioner:
    """Own one fixed bundle under an already scoped config directory, never /etc."""

    def __init__(self, owned_config_root, spec):
        self.expected=render(spec)
        if pwd.getpwnam(spec['service_user']).pw_uid == os.geteuid():
            raise ValueError('app service may not publish privileged configuration')
        root=Path(owned_config_root)
        if not root.is_absolute() or root.resolve(strict=True)!=root:
            raise ValueError('configuration destination must already be provisioned')
        info=root.stat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid!=os.geteuid() or info.st_mode&0o022:
            raise ValueError('configuration destination is not scoped to this controller')
        self.root=root

    def install_pair_templates(self, files):
        if type(files) is not dict or set(files)!=NAMES or files!=self.expected:
            raise ValueError('unexpected fresh-host template set')
        dest=self.root/DIRECTORY
        if os.path.lexists(dest):
            raise ValueError('refusing to replace existing host templates')
        with TemporaryDirectory(prefix='.portable-pair-',dir=self.root) as tmp:
            prepared=Path(tmp)/'bundle'
            prepared.mkdir(mode=0o750)
            for name in sorted(NAMES):
                output=prepared/name
                durable_write(output,files[name].encode('utf-8'))
                output.chmod(0o640)
            sync_dir(prepared)
            # All legitimate writers are serialized by the fresh-host
            # provisioning owner; neither an archive nor a public request can
            # invoke this API. Refuse the existing exact path under that lock.
            if os.path.lexists(dest):
                raise ValueError('template namespace already populated')
            prepared.rename(dest)
            sync_dir(self.root)
        return dest


class InstalledTemplates:
    """Runtime-side proof, never a writer. Controller authenticates the mount."""
    def __init__(self, bundle, owner_uid):
        self.bundle=Path(bundle)
        self.owner_uid=owner_uid

    def install_pair_templates(self, files):
        bundle=self.bundle
        if (bundle.name!=DIRECTORY or bundle.resolve(strict=True)!=bundle
                or type(self.owner_uid) is not int or self.owner_uid==os.geteuid()
                or bundle.stat().st_uid!=self.owner_uid or bundle.stat().st_mode&0o022
                or set(files)!=NAMES):
            raise ValueError('expected independently controlled immutable templates')
        for name,want in files.items():
            path=bundle/name
            info=path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_uid!=bundle.stat().st_uid
                    or info.st_mode&0o022 or info.st_size!=len(want.encode('utf-8'))
                    or path.read_bytes()!=want.encode('utf-8')):
                raise ValueError('installed template differs from fixed declaration')


def prepare_new_vm(spec, binding, request, *, owned_config_root, receiver):
    """Trusted provisioning dispatch with two fixed, distinct owner boundaries.

    The receiver is bound by the already scoped control plane; it cannot be
    defined by an archive or request, and it gains no privilege to write config.
    """
    provisioner=Provisioner(owned_config_root,spec)
    bundle=provisioner.install_pair_templates(provisioner.expected)
    return receiver.activate_new_host(spec,binding,request,bundle=bundle)


def activate_new_vm(spec, admitted, *, inputs, supervisor, bundle, config_owner_uid):
    """Run in admitted application receiver, not the unit/Nginx publisher."""
    if pwd.getpwnam(spec['service_user']).pw_uid!=os.geteuid():
        raise ValueError('fixed receiver must run as the declared service identity')
    return provision(spec,admitted,inputs=inputs,supervisor=supervisor,
                     provisioner=InstalledTemplates(bundle,config_owner_uid))
