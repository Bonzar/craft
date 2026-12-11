"""Advance one pre-provisioned GitOps ref by an immutable image digest."""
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

def advance(raw,product,tag,source,image):
    package=PACKAGES[product]
    target=version(tag,package)
    if not SHA.fullmatch(source) or not digest_ref(package,image) or len(raw)>100_000:
        raise ValueError('invalid release identity')
    d=json.loads(raw,object_pairs_hook=no_duplicates)
    if not isinstance(d,dict) or set(d.get('services',{}))!={product}:raise ValueError('expected one fixed TEST service')
    svc=d['services'][product]
    if svc.get('build') is not None or not digest_ref(package,svc.get('image','')):
        raise ValueError('expected digest-only existing service')
    labels=svc.get('labels',{})
    original=version(labels.get(VERSION_LABEL,''),package)
    if not SHA.fullmatch(labels.get(SOURCE_LABEL,'')):raise ValueError('missing current source pin')
    if target<original:raise ValueError('refuses release downgrade')
    if target==original:
        if (labels[SOURCE_LABEL],svc['image'])!=(source,image):raise ValueError('immutable TEST release changed')
        return raw
    svc['image']=image
    labels.update({VERSION_LABEL:tag,SOURCE_LABEL:source})
    return (json.dumps(d,ensure_ascii=True,indent=2,sort_keys=True)+'\n').encode()

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('product',choices=PACKAGES);p.add_argument('tag')
    p.add_argument('source');p.add_argument('image')
    p.add_argument('--remote',default='https://github.com/Bonzar/craft.git')
    p.add_argument('--stage',choices=('test','prod'),default='test')
    a=p.parse_args()
    if a.stage=='prod' and a.product!='visual':
        raise ValueError('only Visual has a PROD delivery path')
    ref='refs/heads/delivery/portainer/'+a.product+'-'+a.stage
    # Production CLI accepts only the project URL. Tests exercise an explicit
    # local bare Git fixture without a network or an activated manager.
    if a.remote!='https://github.com/Bonzar/craft.git' and (not Path(a.remote).is_absolute() or not Path(a.remote).is_dir()):
        raise ValueError('unexpected delivery repository')
    with tempfile.TemporaryDirectory(prefix='craft-gitops-') as repo:
        def git(*args):
            return subprocess.check_output(['git','-C',repo,*args],stderr=subprocess.DEVNULL)
        git('init','-q')
        def snapshot(branch):
            git('fetch','--no-tags','--depth=1',a.remote,branch)
            tip=git('rev-parse','FETCH_HEAD').decode().strip()
            paths=git('ls-tree','-r','--name-only',tip).decode().splitlines()
            if paths!=['compose.json'] or not git('ls-tree',tip,'compose.json').startswith(b'100644 blob '):
                raise ValueError('unexpected delivery ref layout')
            return tip, git('show',tip+':compose.json')
        def require_test():
            _, test=snapshot('refs/heads/delivery/portainer/visual-test')
            if advance(test,a.product,a.tag,a.source,a.image)!=test:
                raise ValueError('PROD requires the exact Visual TEST release')
        if a.stage=='prod':
            require_test()
        old, raw=snapshot(ref)
        new=advance(raw,a.product,a.tag,a.source,a.image)
        if raw==new:
            print(a.stage.upper()+' delivery ref already at exact release');return
        git('checkout','-q','--detach',old)
        (Path(repo)/'compose.json').write_bytes(new)
        git('add','--','compose.json')
        git('-c','user.name=github-actions[bot]','-c','user.email=41898282+github-actions[bot]@users.noreply.github.com',
            'commit','-qm',a.tag if a.stage=='test' else a.tag+' (Visual PROD)')
        # Exact precondition plus a descendant commit; never force branch writes.
        if a.stage=='prod':
            require_test()
        git('push','--porcelain',a.remote,'HEAD:'+ref)
        published=git('ls-remote','--heads',a.remote,ref).decode().split()
        if published!=[git('rev-parse','HEAD').decode().strip(),ref]:raise ValueError('TEST delivery ref readback changed')
        print(a.stage.upper()+' delivery ref advanced; application health not assessed')
if __name__=='__main__':
    try:main()
    except (ValueError,TypeError,KeyError,AttributeError,subprocess.CalledProcessError) as e:
        raise SystemExit('GitOps refused: '+(str(e) if type(e) is ValueError and not isinstance(e,json.JSONDecodeError)
                         else type(e).__name__)) from None
