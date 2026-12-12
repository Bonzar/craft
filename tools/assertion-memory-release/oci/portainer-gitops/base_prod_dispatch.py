"""Promote only an explicitly selected, signed Base already delivered to TEST."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from advance import advance
from base_prod_gate import (
    IMAGE, NUMBER, REPO, SHA, TAG, api, describe, git_at, policy,
    push_exact_prod_parent, require, snapshot,
)
from qualify_base_test import qualify

WORKFLOW = '.github/workflows/base-prod-gitops.yml'


def authorization(get, run, sha, actor):
    require(NUMBER.fullmatch(run) and SHA.fullmatch(sha) and NUMBER.fullmatch(actor),
            'invalid Base PROD dispatch context')
    run_meta = get(f'actions/runs/{run}')
    require((run_meta.get('id'), run_meta.get('head_sha'), run_meta.get('head_branch'),
             run_meta.get('path'), run_meta.get('event'), run_meta.get('status'),
             run_meta.get('run_attempt')) ==
            (int(run), sha, 'main', WORKFLOW, 'workflow_dispatch', 'in_progress', 1),
            'expected the active first-attempt Base dispatch from main')
    gate = policy(get)
    require(run_meta['actor']['id'] == run_meta['triggering_actor']['id'] == int(actor)
            and int(actor) in gate['reviewers'],
            'only an existing named Base PROD release operator may dispatch')
    return gate


def original_delivery(get, source_run, tag):
    require(NUMBER.fullmatch(source_run) and TAG.fullmatch(tag), 'invalid signed Base release selection')
    event = get(f'actions/runs/{source_run}')
    require(event.get('id') == int(source_run), 'unexpected TEST run identity')
    matched = qualify(event, get)
    require(matched is not None and matched['release_tag'] == tag,
            'selected Base release has no matching successful TEST delivery')
    return matched


def write(root, params, authenticate, delivered):
    run, tag, release, source, image, receipt, config = params
    gate = authenticate()
    exact = delivered()
    require((exact['release_tag'], str(exact['release_id']), exact['source_sha'], exact['image']) ==
            (tag, release, source, image), 'the signed release does not match TEST delivery')
    test, prod = snapshot(root, 'test'), snapshot(root, 'prod')
    pinned = describe(*params, test, prod, gate)
    old, raw = prod
    new = advance(raw, 'base', tag, source, image)
    if new == raw:
        print('Base PROD Git ref already declares the selected image.')
        return
    git_at(root, 'checkout', '-q', '--detach', old)
    (Path(root) / 'compose.json').write_bytes(new)
    git_at(root, 'add', '--', 'compose.json')
    git_at(root, '-c', 'user.name=github-actions[bot]',
           '-c', 'user.email=41898282+github-actions[bot]@users.noreply.github.com',
           'commit', '-qm', tag + ' (Base PROD)')
    require(delivered() == exact and snapshot(root, 'test')[0] == pinned['test_tip']
            and snapshot(root, 'prod')[0] == old and authenticate() == gate,
            'Base TEST delivery, Git refs or dispatcher authorization changed before push')
    push_exact_prod_parent(root, old)
    require(snapshot(root, 'prod')[0] == git_at(root, 'rev-parse', 'HEAD').decode().strip(),
            'Base PROD GitOps readback changed')
    print('Base PROD Git ref advanced; application activation is handled by Portainer.')


def main():
    require((os.environ.get('GITHUB_REPOSITORY'), os.environ.get('GITHUB_REF'),
             os.environ.get('GITHUB_REF_PROTECTED'), os.environ.get('GITHUB_EVENT_NAME'),
             os.environ.get('GITHUB_RUN_ATTEMPT')) ==
            (REPO, 'refs/heads/main', 'true', 'workflow_dispatch', '1'),
            'expected an authorized first-attempt dispatch on protected main')
    run, sha, actor, source_run, tag = (
        os.environ[k] for k in ('GITHUB_RUN_ID', 'GITHUB_SHA', 'GITHUB_ACTOR_ID', 'TEST_RUN_ID', 'RELEASE_TAG'))
    authenticate = lambda: authorization(api, run, sha, actor)
    delivered = lambda: original_delivery(api, source_run, tag)
    if sys.argv[1:] == ['preflight']:
        authenticate()
        delivered()
        return
    require(len(sys.argv) == 6 and sys.argv[1] == 'apply', 'expected preflight or fixed apply command')
    release, source, image, receipt = sys.argv[2:]
    require(IMAGE.fullmatch(image), 'invalid Base digest pin')
    # Docker's image config is used by the existing immutable pin validation.
    config = subprocess.check_output(
        ['docker', 'image', 'inspect', '--format', '{{.Id}}', image], text=True).strip()
    with tempfile.TemporaryDirectory(prefix='craft-base-prod-dispatch-') as root:
        git_at(root, 'init', '-q')
        write(root, (run, tag, release, source, image, receipt, config), authenticate, delivered)


if __name__ == '__main__':
    try:
        main()
    except (TypeError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        raise SystemExit('Base PROD dispatch refused: ' +
                         (str(error) if type(error) is ValueError else type(error).__name__)) from None
