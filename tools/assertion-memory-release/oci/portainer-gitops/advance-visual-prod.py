"""Promote one verified Visual TEST pin to the preexisting PROD branch."""
import argparse,json,subprocess,tempfile
from pathlib import Path
from advance import advance

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('tag')
    p.add_argument('source');p.add_argument('image')
    p.add_argument('--remote',default='https://github.com/Bonzar/craft.git')
    a=p.parse_args()
    ref='refs/heads/delivery/portainer/visual-prod'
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
            if advance(test,'visual',a.tag,a.source,a.image)!=test:
                raise ValueError('PROD requires the exact Visual TEST release')
        require_test()
        old, raw=snapshot(ref)
        new=advance(raw,'visual',a.tag,a.source,a.image)
        if raw==new:
            print('PROD delivery ref already at exact release');return
        git('checkout','-q','--detach',old)
        (Path(repo)/'compose.json').write_bytes(new)
        git('add','--','compose.json')
        git('-c','user.name=github-actions[bot]','-c','user.email=41898282+github-actions[bot]@users.noreply.github.com',
            'commit','-qm',a.tag+' (Visual PROD)')
        # Exact precondition plus a descendant commit; never force branch writes.
        require_test()
        git('push','--porcelain',a.remote,'HEAD:'+ref)
        published=git('ls-remote','--heads',a.remote,ref).decode().split()
        if published!=[git('rev-parse','HEAD').decode().strip(),ref]:raise ValueError('TEST delivery ref readback changed')
        print('PROD delivery ref advanced; application health not assessed')
if __name__=='__main__':
    try:main()
    except (ValueError,TypeError,KeyError,AttributeError,subprocess.CalledProcessError) as e:
        raise SystemExit('GitOps refused: '+(str(e) if type(e) is ValueError and not isinstance(e,json.JSONDecodeError)
                         else type(e).__name__)) from None
