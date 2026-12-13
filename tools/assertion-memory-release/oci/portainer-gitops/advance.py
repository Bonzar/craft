"""Advance one pre-provisioned TEST GitOps ref by an immutable image digest."""
import argparse, json, os, re, subprocess, tempfile
from pathlib import Path

PACKAGES={'base':'assertion-memory','visual':'assertion-memory-visual'}
VERSION=re.compile(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\Z')
SHA=re.compile(r'[a-f0-9]{40}\Z')
VERSION_LABEL='io.bonzar.craft.release'
SOURCE_LABEL='io.bonzar.craft.source'

def version(tag,package):
    prefix=package+'-v'
    match=VERSION.fullmatch(tag.removeprefix(prefix)) if tag.startswith(prefix) else None
    if not match:raise ValueError('invalid product release tag')
    return tuple(map(int,match.groups()))

def no_duplicates(pairs):
    out={}
    for k,v in pairs:
        if k in out:raise ValueError('duplicate configuration key')
        out[k]=v
    return out

def digest_ref(package,image):
    return re.fullmatch(r'ghcr\.io/bonzar/'+re.escape(package)+r'@sha256:[a-f0-9]{64}',image)

def advance(raw,product,tag,source,image,*,pg75_evidence=None):
    package=PACKAGES[product]
    target=version(tag,package)
    pg75_test = pg75_evidence is not None
    if not SHA.fullmatch(source) or not digest_ref(package,image) or len(raw)>(400_000 if pg75_test else 100_000):
        raise ValueError('invalid release identity')
    d=json.loads(raw,object_pairs_hook=no_duplicates)
    if not isinstance(d,dict):raise ValueError('expected TEST service document')
    names=set(d.get('services',{}))
    if pg75_test:
        from pg75_delivery_contract import PG_SERVICES, attach_pg75_services
    if (pg75_test and product!='base') or (names!={product} and
        not (pg75_test and names==PG_SERVICES)):
        raise ValueError('expected one fixed TEST service or admitted Base PG75 shape')
    svc=d['services'][product]
    if svc.get('build') is not None or not digest_ref(package,svc.get('image','')):
        raise ValueError('expected digest-only existing service')
    labels=svc.get('labels',{})
    original=version(labels.get(VERSION_LABEL,''),package)
    if not SHA.fullmatch(labels.get(SOURCE_LABEL,'')):raise ValueError('missing current source pin')
    if target<original:raise ValueError('refuses release downgrade')
    if target==original:
        if (labels[SOURCE_LABEL],svc['image'])!=(source,image):raise ValueError('immutable TEST release changed')
        if not pg75_test:
            return raw
        if names==PG_SERVICES:
            before=json.dumps(d,sort_keys=True)
            attach_pg75_services(d,tag,source,image,pg75_evidence,previous_image=image)
            if before!=json.dumps(d,sort_keys=True):
                raise ValueError('immutable PostgreSQL TEST layout changed')
            return raw
        raise ValueError('immutable TEST storage profile changed')
    previous_image=svc['image']
    svc['image']=image
    labels.update({VERSION_LABEL:tag,SOURCE_LABEL:source})
    if pg75_test:
        attach_pg75_services(d,tag,source,image,pg75_evidence,previous_image=previous_image)
    return (json.dumps(d,ensure_ascii=True,indent=2,sort_keys=True)+'\n').encode()

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('product',choices=PACKAGES);p.add_argument('tag')
    p.add_argument('source');p.add_argument('image')
    p.add_argument('--remote',default='https://github.com/Bonzar/craft.git')
    p.add_argument('--pg75-evidence',type=Path)
    a=p.parse_args()
    ref='refs/heads/delivery/portainer/'+a.product+'-test'
    if a.pg75_evidence is not None and (
        a.remote!='https://github.com/Bonzar/craft.git' or
        tuple(os.environ.get(key) for key in ('GITHUB_REPOSITORY','GITHUB_REF','GITHUB_REF_PROTECTED',
                                              'GITHUB_EVENT_NAME','GITHUB_JOB','GITHUB_SHA')) !=
        ('Bonzar/craft','refs/heads/main','true','pull_request','deliver_test_git',a.source)
    ):
        raise ValueError('PostgreSQL TEST delivery requires the ordinary protected release job')
    # Production CLI accepts only the project URL. Tests exercise an explicit
    # local bare Git fixture without a network or an activated manager.
    if a.remote!='https://github.com/Bonzar/craft.git' and (not Path(a.remote).is_absolute() or not Path(a.remote).is_dir()):
        raise ValueError('unexpected delivery repository')
    with tempfile.TemporaryDirectory(prefix='craft-gitops-') as repo:
        def git(*args):
            return subprocess.check_output(['git','-C',repo,*args],stderr=subprocess.DEVNULL)
        git('init','-q')
        git('fetch','--no-tags','--depth=1',a.remote,ref)
        old=git('rev-parse','FETCH_HEAD').decode().strip()
        paths=git('ls-tree','-r','--name-only',old).decode().splitlines()
        if paths!=['compose.json'] or not git('ls-tree',old,'compose.json').startswith(b'100644 blob '):
            raise ValueError('unexpected TEST delivery ref layout')
        raw=git('show',old+':compose.json')
        new=advance(raw,a.product,a.tag,a.source,a.image,pg75_evidence=None if a.pg75_evidence is None else json.loads(a.pg75_evidence.read_bytes(),object_pairs_hook=no_duplicates))
        if raw==new:
            print('TEST delivery ref already at exact release');return
        git('checkout','-q','--detach',old)
        (Path(repo)/'compose.json').write_bytes(new)
        git('add','--','compose.json')
        git('-c','user.name=github-actions[bot]','-c','user.email=41898282+github-actions[bot]@users.noreply.github.com',
            'commit','-qm',a.tag)
        # Exact precondition plus a descendant commit; never force branch writes.
        git('push','--porcelain',a.remote,'HEAD:'+ref)
        published=git('ls-remote','--heads',a.remote,ref).decode().split()
        if published!=[git('rev-parse','HEAD').decode().strip(),ref]:raise ValueError('TEST delivery ref readback changed')
        print('TEST delivery ref advanced; application health not assessed')
if __name__=='__main__':
    try:main()
    except (ValueError,TypeError,KeyError,AttributeError,subprocess.CalledProcessError) as e:
        raise SystemExit('TEST GitOps refused: '+(str(e) if type(e) is ValueError and not isinstance(e,json.JSONDecodeError)
                         else type(e).__name__)) from None
