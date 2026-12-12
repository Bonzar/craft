"""Pre-review identity and post-review, scope-fenced Base PROD GitOps writer."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from advance import advance

REPO = 'Bonzar/craft'
REMOTE = f'https://github.com/{REPO}.git'
ENV = 'configured-release-base-prod'
REF = {lane:f'refs/heads/delivery/portainer/base-{lane}' for lane in ('test','prod')}
SHA = re.compile('[a-f0-9]{40}')
DIGEST = re.compile('sha256:[a-f0-9]{64}')
TAG = re.compile(r'assertion-memory-v(0|[1-9][0-9]*)[.](0|[1-9][0-9]*)[.](0|[1-9][0-9]*)')
IMAGE = re.compile('ghcr[.]io/bonzar/assertion-memory@sha256:[a-f0-9]{64}')
NUMBER = re.compile('[1-9][0-9]*')


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def api(path):
    return json.loads(subprocess.check_output(['gh','api',f'repos/{REPO}/{path}']))


def policy(get=api):
    origin=f'environments/{ENV}'
    e=get(origin)
    require(e['name']==ENV and type(e['id']) is int and e['id']>0
            and e.get('can_admins_bypass') is False
            and e['deployment_branch_policy']==dict(protected_branches=False,custom_branch_policies=True),
            'protected main-only PROD environment with bypass disabled is required')
    rules=[r for r in e['protection_rules'] if r['type']=='required_reviewers']
    require(len(rules)==1 and bool(rules[0]['reviewers']), 'required PROD reviewers are missing')
    reviewers = rules[0]['reviewers']
    require(all(r['type']=='User' and type(r['reviewer']['id']) is int and r['reviewer']['id']>0
                for r in reviewers), 'only the existing individually named reviewers are supported')
    branches=get(origin+'/deployment-branch-policies?per_page=100')
    require(branches['total_count']==len(branches['branch_policies'])==1
            and branches['branch_policies'][0]['name']=='main'
            and branches['branch_policies'][0]['type']=='branch'
            and get('branches/main')['protected'] is True,
            'only protected main may promote Base')
    return dict(environment=e['id'],reviewers=sorted({r['reviewer']['id'] for r in reviewers}),
                prevent_self_review=bool(rules[0]['prevent_self_review']))


def approval(get, run, gate, comment):
    rows=[r for r in get(f'actions/runs/{run}/approvals')
          if any(e['id']==gate['environment'] and e['name']==ENV for e in r['environments'])]
    require(len(rows)==1 and rows[0]['state']=='approved'
            and rows[0]['user']['id'] in gate['reviewers'] and rows[0]['comment']==comment,
            'the authorized reviewer must confirm the scoped live TEST check in the approval comment')


def active_attempt(get, run, sha, attempt):
    require(NUMBER.fullmatch(run) and NUMBER.fullmatch(attempt),
            'invalid protected PROD workflow run or attempt')
    row=get(f'actions/runs/{run}')
    require(str(row.get('id'))==run and SHA.fullmatch(sha or '')
            and row.get('head_sha')==sha and row.get('head_branch')=='main'
            and row.get('path')=='.github/workflows/base-prod-gitops.yml'
            and row.get('event')=='workflow_run' and row.get('run_attempt')==int(attempt)
            and row.get('status')=='in_progress',
            'the exact protected PROD workflow attempt must still be active')


def active_writer_attempt(get, run, sha, attempt):
    active_attempt(get, run, sha, attempt)
    if attempt=='1':
        return
    first=get(f'actions/runs/{run}/attempts/1/jobs?per_page=100')
    require(first['total_count']==len(first['jobs']),
            'incomplete first-attempt Base PROD job history')
    for name, allowed in (('authorize_base_prod', {'success'}),
                          ('promote_base_prod', {'failure','timed_out'})):
        jobs=[job for job in first['jobs'] if job['name']==name]
        require(len(jobs)==1 and jobs[0].get('run_id')==int(run)
                and jobs[0].get('run_attempt')==1 and jobs[0].get('head_sha')==sha
                and jobs[0].get('status')=='completed' and jobs[0].get('conclusion') in allowed,
                'Base PROD retry requires the original successful authorization and a failed writer')


def authorize_pin(get, prior, run, sha):
    require(type(prior) is dict and prior.get('run')==run, 'the review pin belongs to another run')
    active_attempt(get, run, sha, '1')
    gate=policy(get)
    require(prior.get('policy')==gate, 'the protected PROD approval policy changed')
    approval(get,run,gate,challenge(prior))
    return packed(prior)


def git_at(root, *args):
    return subprocess.check_output(['git','-C',root,*args],stderr=subprocess.DEVNULL)


def snapshot(root, lane):
    ref=REF[lane]
    git_at(root,'fetch','--no-tags','--depth=1',REMOTE,ref)
    tip=git_at(root,'rev-parse','FETCH_HEAD').decode().strip()
    require(SHA.fullmatch(tip) and git_at(root,'ls-tree','-r','--name-only',tip)==b'compose.json\n'
            and git_at(root,'ls-tree',tip,'compose.json').startswith(b'100644 blob '),
            'unexpected Base GitOps ref layout')
    return tip,git_at(root,'show',tip+':compose.json')


def describe(run, tag, release, source, image, receipt, config, test, prod, gate):
    require(NUMBER.fullmatch(run) and NUMBER.fullmatch(release) and TAG.fullmatch(tag) and SHA.fullmatch(source)
            and IMAGE.fullmatch(image) and DIGEST.fullmatch(receipt) and DIGEST.fullmatch(config)
            and SHA.fullmatch(test[0]) and SHA.fullmatch(prod[0]), 'invalid pinned Base release data')
    require(advance(test[1],'base',tag,source,image)==test[1], 'Base TEST does not declare this exact release')
    advance(prod[1],'base',tag,source,image)  # Refuse downgrade or changed immutable PROD identity.
    return dict(run=run,tag=tag,release=release,source=source,image=image,receipt=receipt,config=config,
                test_tip=test[0],prod_tip=prod[0],policy=gate)


def packed(witness):
    return json.dumps(witness,sort_keys=True,separators=(',',':'))


def challenge(witness):
    return 'Base TEST healthy; verified exact image and config: '+hashlib.sha256(
        packed(witness).encode('ascii')).hexdigest()


def review_summary(w):
    return f"""## Base PROD: confirm the actual TEST runtime

- Release: `{w['tag']}`, GitHub release ID `{w['release']}`, source `{w['source']}`
- Immutable TEST image: `{w['image']}`
- Signed-receipt asset hash: `{w['receipt']}`
- Exact Linux amd64 image config ID: `{w['config']}`
- TEST ref: `{w['test_tip']}`; pre-review PROD ref: `{w['prod_tip']}`

Use the existing authorized read-only Manager VM access. In the current TEST Manager's
nested Docker, inspect `craft-base-test-base-1` only. Confirm `State.Running=true`,
`State.Health.Status=healthy`, `Config.Image` equals the pinned TEST image above and
`Image` equals its Linux amd64 config ID above. Do not copy container environment or
secrets. Generic HTTP health or the Git ref alone do not qualify.

Only if all four observations match, approve this deployment using this **exact comment**:

```text
{challenge(w)}
```

GitHub records the reviewer's observation. The workflow does not independently read
the VM; it separately rechecks signature, deployment policy, TEST and PROD refs after approval.
"""


def observe(root, run, tag, release, source, image, receipt, config):
    from qualify_base_test import qualify
    with open(os.environ['GITHUB_EVENT_PATH']) as f:
        delivery=qualify(json.load(f)['workflow_run'])
    require(delivery is not None and (delivery['release_tag'],str(delivery['release_id']),
            delivery['source_sha'],delivery['image'])==(tag,release,source,image),
            'signed Base tuple no longer matches its original successful TEST delivery')
    pin=describe(run,tag,release,source,image,receipt,config,
                 snapshot(root,'test'),snapshot(root,'prod'),policy())
    return pin | {'upstream_run':delivery['upstream_run'],'upstream_attempt':delivery['upstream_attempt']}


def push_exact_prod_parent(root, expected):
    # A server-side lease compares the destination exactly, even if it was
    # rewound to an ancestor that would otherwise accept a normal push. This
    # writer can only push a single fast-forward child of that exact tip.
    parent=git_at(root,'rev-list','--parents','-n','1','HEAD').decode().split()
    require(SHA.fullmatch(expected) and len(parent)==2 and parent[1]==expected,
            'Base PROD writer did not construct one exact fast-forward child')
    ref=REF['prod']
    git_at(root,'push','--porcelain',f'--force-with-lease={ref}:{expected}',REMOTE,'HEAD:'+ref)


def write(root, prior, params, *, check_active=None):
    actual=observe(root,*params)
    require(packed(actual)==packed(prior), 'pinned release, GitOps refs or PROD policy drifted after review')
    approval(api,actual['run'],actual['policy'],challenge(actual))
    old,raw=snapshot(root,'prod')
    require(old==actual['prod_tip'], 'Base PROD ref drifted before the write')
    new=advance(raw,'base',actual['tag'],actual['source'],actual['image'])
    require(snapshot(root,'test')[0]==actual['test_tip'], 'Base TEST ref drifted before the write')
    if raw==new:
        print('Base PROD Git pin already matches the approved release; runtime not independently verified.')
        return
    git_at(root,'checkout','-q','--detach',old)
    (Path(root)/'compose.json').write_bytes(new)
    git_at(root,'add','--','compose.json')
    git_at(root,'-c','user.name=github-actions[bot]',
           '-c','user.email=41898282+github-actions[bot]@users.noreply.github.com',
           'commit','-qm',actual['tag']+' (Base PROD)')
    # Standard Base writers serialize on craft-base-gitops. The destination
    # lease and immediately preceding rechecks also refuse changed scoped refs.
    require(snapshot(root,'test')[0]==actual['test_tip']
            and snapshot(root,'prod')[0]==old and policy()==actual['policy'],
            'Base GitOps refs or PROD authorization changed prior to publish')
    if check_active is not None:
        check_active()
    approval(api,actual['run'],actual['policy'],challenge(actual))
    push_exact_prod_parent(root,old)
    require(snapshot(root,'prod')[0]==git_at(root,'rev-parse','HEAD').decode().strip(),
            'Base PROD GitOps readback changed')
    print('Base PROD Git ref advanced. Confirm the running PROD digest and health separately.')


def main():
    require((len(sys.argv)==8 and sys.argv[1] in ('prepare','apply'))
            or (len(sys.argv)==2 and sys.argv[1]=='authorize'), 'expected fixed Base operation')
    attempt=os.environ.get('GITHUB_RUN_ATTEMPT','')
    require((os.environ.get('GITHUB_REPOSITORY'),os.environ.get('GITHUB_REF'),
             os.environ.get('GITHUB_REF_PROTECTED'),os.environ.get('GITHUB_EVENT_NAME'))
            ==(REPO,'refs/heads/main','true','workflow_run') and NUMBER.fullmatch(attempt)
            and (sys.argv[1]=='apply' or attempt=='1'),
            'expected a protected main automatic continuation with first-attempt authorization')
    run=os.environ['GITHUB_RUN_ID']
    sha=os.environ['GITHUB_SHA']
    if sys.argv[1]=='authorize':
        pin=authorize_pin(api,json.loads(os.environ['BASE_REVIEW_PIN']),run,sha)
        with open(os.environ['GITHUB_OUTPUT'],'a') as f:
            print('pin='+pin,file=f)
        return
    mode,tag,release,source,image,receipt,config=sys.argv[1:]
    params=run,tag,release,source,image,receipt,config
    with tempfile.TemporaryDirectory(prefix='craft-base-prod-gitops-') as root:
        git_at(root,'init','-q')
        if mode=='prepare':
            pin=observe(root,*params)
            with open(os.environ['GITHUB_OUTPUT'],'a') as f:
                print('pin='+packed(pin),file=f)
            with open(os.environ['GITHUB_STEP_SUMMARY'],'a') as f:
                print(review_summary(pin),file=f)
        else:
            active_writer_attempt(api,run,sha,attempt)
            write(root,json.loads(os.environ['BASE_REVIEW_PIN']),params,
                  check_active=lambda:active_attempt(api,run,sha,attempt))


if __name__=='__main__':
    try:main()
    except (TypeError,ValueError,KeyError,subprocess.CalledProcessError) as error:
        raise SystemExit('Base PROD GitOps refused: '+
            (str(error) if type(error) is ValueError else type(error).__name__)) from None
