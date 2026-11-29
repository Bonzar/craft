"""Activate one already admitted app pair with the existing release journal.

The configured receiver/supervisor adapter is deliberately not supplied here.
Every callback is controller-owned; packages cannot select or execute it.
"""
from dataclasses import dataclass, asdict
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat

from install_pair import install_new
from release_core import activate, checked_release, current_target, recover_activation, sync_dir

PIN = re.compile('[a-f0-9]{64}')
REV = re.compile('[a-f0-9]{40}')


@dataclass(frozen=True)
class Pair:
    base_revision: str
    base_sha: str
    visual_revision: str
    visual_sha: str
    runtime_sha: str
    requirements_sha: str

    def __post_init__(self):
        if not all(type(v) is str and (REV if k.endswith('revision') else PIN).fullmatch(v)
                   for k,v in asdict(self).items()):
            raise ValueError('invalid protected pair identity')

    def bytes(self):
        return json.dumps(asdict(self),sort_keys=True,separators=(',',':')).encode()+b'\n'

    @property
    def name(self):
        return self.base_revision+'-'+hashlib.sha256(self.bytes()).hexdigest()


def release_pair(location):
    seal=location/'.portable-pair-v1.json'
    if seal.is_symlink() or not seal.is_file() or seal.stat().st_size>1024:
        raise ValueError('missing sealed portable pair')
    raw=seal.read_bytes()
    pair=Pair(**json.loads(raw))
    if pair.bytes()!=raw or pair.name!=location.name:
        raise ValueError('portable release identity diverged')
    return pair


def durable_write(path, data):
    with path.open('xb') as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def update(root, admitted, *, inputs, supervisor, prepare=install_new):
    """Controller entry: one qualified transaction under pre-provisioned deploy.lock.

    The supervisor implements select(path, pair), smoke(path, pair), and stop().
    Its select must stop the old writer before starting the fixed new launch
    entrypoint, and verify no previous writer remains. Runtime configs and
    credentials are separately owned by that supervisor.
    """
    root=Path(root)
    if (type(admitted) is not Pair or not root.is_absolute()
            or root.resolve(strict=True)!=root or (root/'releases').resolve(strict=True)!=root/'releases'):
        raise ValueError('unexpected receiver root or identity')
    fd=os.open(root/'deploy.lock',os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd,'rb+') as lock:
        info=os.fstat(lock.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid!=os.geteuid() or info.st_nlink!=1
                or info.st_mode & 0o077 or not os.path.samestat(info,(root/'deploy.lock').lstat())):
            raise ValueError('untrusted configured release lock')
        fcntl.flock(lock,fcntl.LOCK_EX)
        if not os.path.samestat(info,(root/'deploy.lock').lstat()):
            raise ValueError('configured release lock changed')

        def hook(_, action, location):
            if action=='stop':
                supervisor.stop()
                return
            pair=release_pair(location)
            if action in ('restart','restore'):
                supervisor.select(location,pair)
            elif action=='smoke':
                if supervisor.smoke(location,pair) is not True:
                    raise RuntimeError('paired HTTP smoke failed')
            else:
                raise ValueError('unexpected activation phase')

        recover_activation(root,None,hook)
        current=current_target(root)
        if current is not None:
            release_pair(checked_release(root,Path(current).name))
        target=root/'releases'/admitted.name
        if os.path.lexists(target):
            if str(target)!=current or release_pair(checked_release(root,target.name))!=admitted:
                raise ValueError('existing candidate requires independent review')
            hook(None,'smoke',target)
            return target

        visual=inputs.get('visual_expected',{})
        if (any(inputs.get(k)!=getattr(admitted,k)
                for k in ('base_revision','base_sha','runtime_sha','requirements_sha'))
                or visual.get('revision')!=admitted.visual_revision or visual.get('static_sha')!=admitted.visual_sha):
            raise ValueError('prepared inputs differ from protected pair identity')
        # install_new never applies state, calls a running app or changes current.
        prepare(target,**inputs)
        durable_write(target/'.portable-pair-v1.json',admitted.bytes())
        durable_write(target/'.prepared-v1',b'ok\n')
        sync_dir(target)
        sync_dir(target.parent)
        activate(root,target,None,hook)
        return target
