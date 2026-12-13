"""Signed launch permit for the disconnected, loopback PostgreSQL profile."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
from subprocess import run
from tempfile import TemporaryDirectory
from time import time

from .pg_sealed_profile import CUSTODY, _distinct


def _protected(path, limit):
    if path.resolve() != path:
        raise ValueError('redirected PostgreSQL launch permit')
    with os.fdopen(os.open(path, os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC), 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid not in (0,os.geteuid()) or
                info.st_nlink != 1 or stat.S_IMODE(info.st_mode) & 0o077):
            raise ValueError('unprotected PostgreSQL launch permit')
        raw = stream.read(limit+1)
    if len(raw)>limit:
        raise ValueError('oversized PostgreSQL launch permit')
    return raw


def verify_launch_admission(config_path, config_bytes, identity):
    directory = config_path.parent
    payload = _protected(directory/'pg-launch-admission.json',4096)
    signature = _protected(directory/'pg-launch-admission.sig',4096)
    with TemporaryDirectory(prefix='base-pg-admission-') as scratch:
        body, proof = (Path(scratch)/name for name in ('payload','proof'))
        body.write_bytes(payload)
        proof.write_bytes(signature)
        verification = run(['/usr/bin/openssl','dgst','-sha256','-verify',str(CUSTODY/'review-public.pem'),
                            '-signature',str(proof),str(body)], capture_output=True,timeout=3,
                           check=False,env={'PATH':'/usr/bin'})
    if verification.returncode != 0:
        raise ValueError('PostgreSQL launch permit signature invalid')
    permit = json.loads(payload,object_pairs_hook=_distinct)
    fields = {'purpose','stage','release','generation','config_sha256','mount_sha256','issued_at','expires_at'}
    if (type(permit) is not dict or set(permit) != fields or
            (permit['purpose'],permit['stage']) != ('disconnected-postgresql-runtime','test') or
            (permit['release'],permit['generation']) != identity or
            permit['config_sha256'] != sha256(config_bytes).hexdigest() or
            type(permit['mount_sha256']) is not str or not re.fullmatch('[0-9a-f]{64}',permit['mount_sha256'])):
        raise ValueError('PostgreSQL launch permit identity differs')
    issued, expires = permit['issued_at'], permit['expires_at']
    if type(issued) is not int or type(expires) is not int or not issued <= time() < expires:
        raise ValueError('PostgreSQL launch permit is not current')
    return permit['mount_sha256']
