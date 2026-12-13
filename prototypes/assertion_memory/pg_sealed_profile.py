"""Startup custody for one disconnected review-only build, no runtime admission."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
from subprocess import run

PACKAGE=Path(__file__).resolve().parents[2]
CUSTODY=PACKAGE/'seal-review'
_DRIVER='3.2.13'
_MONIUM_SERVICE_TEMPLATE=(
    'tools/assertion-memory-hosted-mcp/monium-trace-collector/assertion-monium-traces@.service'
)

def seal_manifest_path_allowed(name):
    return ('..' not in Path(name).parts and
            (name==_MONIUM_SERVICE_TEMPLATE or
             re.fullmatch(r'(?:prototypes|tools)/[a-zA-Z0-9_./-]+',name) is not None))

def _read(path,limit):
    if path.resolve()!=path:
        raise ValueError('sealed PostgreSQL package path redirected')
    with os.fdopen(os.open(path,os.O_RDONLY|os.O_CLOEXEC|os.O_NOFOLLOW|os.O_NONBLOCK),'rb') as stream:
        info=os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=0 or info.st_nlink!=1 or info.st_mode&0o022:
            raise ValueError('sealed PostgreSQL file custody differs')
        data=stream.read(limit+1)
    if len(data)>limit:raise ValueError('sealed PostgreSQL package exceeds reviewed bound')
    return data

def _receipt():
    return _read(CUSTODY/'receipt.json',200000)

def _distinct(pairs):
    doc=dict(pairs)
    if len(doc)!=len(pairs):raise ValueError('sealed receipt has duplicate keys')
    return doc

def migration_pin():
    manifest=json.loads(_receipt(),object_pairs_hook=_distinct)['files']
    selected=[(int(match[1]),h) for path,h in manifest.items()
        if (match:=re.fullmatch(r'prototypes/assertion_memory/db_adapters/postgres_migrations/([0-9]{4})_[a-z0-9_]+[.]sql',path))]
    answer=sorted(selected)
    if len(answer) not in (72,73,74,75) or [i for i,_ in answer]!=list(range(1,len(answer)+1)):
        raise ValueError('sealed migration numbering differs')
    return answer

def verify_seal(release,generation):
    import psycopg,psycopg_binary
    if psycopg.__version__!=_DRIVER or psycopg_binary.__version__!=_DRIVER or psycopg.pq.__impl__!='binary':
        raise ValueError('native PostgreSQL driver pin differs')
    receipt=_receipt()
    if sha256(receipt).hexdigest()!=generation:
        raise ValueError('sealed PostgreSQL manifest release identity differs')
    envelope=json.loads(receipt,object_pairs_hook=_distinct)
    if set(envelope)!={'release','stage','purpose','identity','driver','files'} or (envelope['release'],
       envelope['stage'],envelope['purpose'],envelope['driver'])!=(release,'test','disconnected-private-review',_DRIVER):
        raise ValueError('sealed PostgreSQL review purpose differs')
    if envelope['identity']!='0740d9145607597ad3595989878490fccf972233':
        raise ValueError('sealed PostgreSQL source pin differs')
    for p,n in ((CUSTODY/'receipt.sig',4096),(CUSTODY/'review-public.pem',8192)):_read(p,n)
    anchored=run(['/usr/bin/openssl','dgst','-sha256','-verify',str(CUSTODY/'review-public.pem'),'-signature',
                  str(CUSTODY/'receipt.sig'),str(CUSTODY/'receipt.json')],
                 capture_output=True,timeout=3,check=False,env={'PATH':'/usr/bin'})
    if anchored.returncode!=0:
        raise ValueError('sealed PostgreSQL review signature invalid')
    files=envelope['files']
    actual={str(path.relative_to(PACKAGE)) for tree in ('prototypes','tools') for path in (PACKAGE/tree).rglob('*') if path.is_file()}
    if set(files)!=actual:
        raise ValueError('sealed PostgreSQL package file set differs')
    for rel,digest in files.items():
        if not seal_manifest_path_allowed(rel) or not re.fullmatch('[a-f0-9]{64}',digest):
            raise ValueError('sealed PostgreSQL package manifest path differs')
        if sha256(_read(PACKAGE/rel,8*1024*1024)).hexdigest()!=digest:
            raise ValueError('sealed PostgreSQL package file digest differs')
    migration_pin()
    return envelope
