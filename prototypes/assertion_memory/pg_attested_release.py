"""Offline verification of the ordinary Base release for the PG75 TEST lane."""
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess

from .pg_sealed_profile import PACKAGE, _distinct, seal_manifest_path_allowed

PROOF = Path('/run/craft-base-release')
TRUST = Path('/run/craft-base-release-trust')
HEX = r'[0-9a-f]{64}'
MIGRATION = re.compile(r'prototypes/assertion_memory/db_adapters/postgres_migrations/([0-9]{4})_[a-z0-9_]+\.sql')


def protected(path, limit):
    # Both directories are fixed, independently provisioned host binds.
    if path.resolve() != path:
        raise ValueError('redirected Base attestation input')
    for entry in (*path.parents, path):
        info = entry.stat()
        if info.st_uid != 0 or info.st_mode & 0o022 or os.statvfs(entry).f_flag & os.ST_RDONLY == 0:
            # Container root and /run need not themselves be read-only mounts.
            if entry not in (Path('/'), Path('/run')) or info.st_uid != 0 or info.st_mode & 0o022:
                raise ValueError('unprotected Base attestation input')
    with os.fdopen(os.open(path, os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK),'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError('invalid Base attestation input')
        data = stream.read(limit+1)
    if len(data)>limit:
        raise ValueError('oversized Base attestation input')
    return data


def verify(config_bytes, release, generation):
    import psycopg, psycopg_binary
    if (psycopg.__version__, psycopg_binary.__version__, psycopg.pq.__impl__) != ('3.2.13','3.2.13','binary'):
        raise ValueError('native PostgreSQL driver pin differs')
    source = (PACKAGE/'REVISION').read_text().strip()
    tag = (PACKAGE/'BASE_RELEASE_TAG').read_text().strip()
    if not re.fullmatch('[0-9a-f]{40}',source) or tag != release:
        raise ValueError('unresolved packaged Base release')
    receipt = PROOF/'craft-oci-receipt.json'
    raw = protected(receipt,16384)
    doc = json.loads(raw, object_pairs_hook=_distinct)
    profile = doc['storage_profile_test']
    manifest = PROOF/'oci-manifest.json'
    manifest_raw = protected(manifest,131072)
    image_digest = 'sha256:'+sha256(manifest_raw).hexdigest()
    files = (PACKAGE/'SHA256SUMS').read_bytes()
    if (any(doc.get(k) != v for k,v in dict(repo='Bonzar/craft',product='base',
            release_tag=tag,source_sha=source,image_digest=image_digest,payload_sha256=generation,
            image='ghcr.io/bonzar/assertion-memory@'+image_digest,anonymous_pull='PASS').items())
        or any(profile.get(k) != v for k,v in dict(stage='test',profile='scoped_update',ledger_version=78,
            authorization='base-actions-v1',source_sha=source,image_digest=image_digest,
            payload_manifest_sha256=sha256(files).hexdigest(),
            config_sha256=sha256(config_bytes).hexdigest()).items())
        or not re.fullmatch(HEX, profile.get('mount_sha256',''))):
        raise ValueError('attested Base PostgreSQL binding differs')
    gh, root = TRUST/'gh', TRUST/'trusted-root.jsonl'
    protected(gh, 150_000_000)
    protected(root, 2_000_000)
    for subject, bundle, workflow in (
        (receipt,PROOF/'receipt.bundle.jsonl','release-craft-service.yml'),
        (manifest,PROOF/'image.bundle.jsonl','prepare-craft-release-image.yml'),
    ):
        protected(bundle, 2_000_000)
        subprocess.run([str(gh),'attestation','verify',str(subject),'--bundle',str(bundle),
            '--custom-trusted-root',str(root),'--repo','Bonzar/craft',
            '--signer-workflow','Bonzar/craft/.github/workflows/'+workflow,
            '--signer-digest',source,'--source-ref','refs/heads/main','--source-digest',source,
            '--predicate-type','https://slsa.dev/provenance/v1','--deny-self-hosted-runners'],
            check=True,timeout=30,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,env={'PATH':'/usr/bin','HOME':'/tmp'})
    if protected(receipt,16384)!=raw or protected(manifest,131072)!=manifest_raw:
        raise ValueError('Base attestation input changed')
    ledger, names = [], set()
    for line in files.decode().splitlines():
        digest, _, name = line.partition('  ')
        relative = PurePosixPath(name)
        path = PACKAGE/relative
        if (not re.fullmatch(HEX,digest) or not name or relative.is_absolute() or '..' in relative.parts
                or relative in names or path.resolve()!=path or sha256(path.read_bytes()).hexdigest()!=digest):
            raise ValueError('attested Base payload file differs')
        names.add(relative)
        if match:=MIGRATION.fullmatch(relative.as_posix()):
            ledger.append((int(match[1]),digest))
    actual = {p.relative_to(PACKAGE) for tree in ('prototypes','tools')
              for p in (PACKAGE/tree).rglob('*') if p.is_file()}
    if (actual != {name for name in names if name.parts[0] in ('prototypes','tools')}
            or any(not seal_manifest_path_allowed(name.as_posix()) for name in actual)):
        raise ValueError('attested Base payload coverage differs')
    ledger.sort()
    encoded = (json.dumps(ledger, separators=(',',':'))+'\n').encode()
    if ([version for version,_ in ledger] != list(range(1,79))
            or sha256(encoded).hexdigest()!=profile.get('ledger_sha256')):
        raise ValueError('attested Base PostgreSQL ledger differs')
    return profile['mount_sha256'], ledger
