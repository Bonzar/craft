"""Select the exact immutable Base release behind a successful ordinary TEST delivery."""
import base64
import json
import os
import posixpath
import re
import subprocess

from advance import advance, no_duplicates
from pg75_delivery_contract import PG_TEST_BINDS

REPO = 'Bonzar/craft'
PREFIX = f'repos/{REPO}/'
BASE_BRANCH = 'release-please--branches--main--components--assertion-memory'
DELIVERY = 'service (base, assertion-memory, prototypes/assertion_memory) / deliver_test_git'
SHA = re.compile('[a-f0-9]{40}')
TAG = re.compile('assertion-memory-v(0|[1-9][0-9]*)[.](0|[1-9][0-9]*)[.](0|[1-9][0-9]*)')
IMAGE = re.compile('ghcr[.]io/bonzar/assertion-memory@sha256:[a-f0-9]{64}')

def api(path):
    return json.loads(subprocess.check_output(['gh', 'api', PREFIX + path]))

def document(get, path):
    return json.loads(base64.b64decode(get(path)['content']), object_pairs_hook=no_duplicates)

def run_identity(run):
    return (run.get('path') == '.github/workflows/release-please.yml'
            and run.get('event') == 'pull_request'
            and run.get('head_branch') == BASE_BRANCH
            and run.get('repository', {}).get('full_name') == REPO
            and run.get('head_repository', {}).get('full_name') == REPO
            and SHA.fullmatch(run.get('head_sha', ''))
            and type(run.get('id')) is int and run['id'] > 0
            and type(run.get('run_attempt')) is int and run['run_attempt'] > 0)

def qualify(event, get=api):
    if not run_identity(event):
        return None
    current = get(f"actions/runs/{event['id']}")
    if (not run_identity(current) or current['id'] != event['id']
            or current['head_sha'] != event['head_sha'] or current['run_attempt'] != event['run_attempt']
            or current.get('status') != 'completed'):
        return None
    jobs = get(f"actions/runs/{current['id']}/attempts/{current['run_attempt']}/jobs?per_page=100")
    if jobs.get('total_count') != len(jobs['jobs']):
        raise ValueError('unexpected release jobs page')
    stock = [j for j in jobs['jobs'] if j['name'] == DELIVERY]
    failed = [j['name'] for j in jobs['jobs'] if j['conclusion'] in ('failure', 'cancelled', 'timed_out')]
    if len(stock) != 1 or current['conclusion'] != 'success' or failed:
        return None
    if stock[0]['conclusion'] != 'success':
        # GitHub can re-evaluate successful prerequisites on a job retry. An
        # already published release may then skip delivery. Reuse only the
        # explicit successful first attempt of this exact original release run.
        if (current['run_attempt'] <= 1 or current['conclusion'] != 'success'
                or stock[0]['conclusion'] != 'skipped'):
            return None
        first = get(f"actions/runs/{current['id']}/attempts/1/jobs?per_page=100")
        prior = [j for j in first['jobs'] if j['name'] == DELIVERY]
        if first.get('total_count') != len(first['jobs']) or len(prior) != 1 or prior[0]['conclusion'] != 'success':
            return None
    def trusted(pr):
        return (pr.get('merged_at') and pr['merged_at'] <= current['created_at']
                and pr['state'] == 'closed' and pr['user']['login'] == 'bonzar-craft-release[bot]'
                and pr['head']['ref'] == BASE_BRANCH and pr['head']['sha'] == current['head_sha']
                and pr['head']['repo']['full_name'] == REPO
                and pr['base']['ref'] == 'main' and pr['base']['repo']['full_name'] == REPO
                and SHA.fullmatch(pr.get('merge_commit_sha', '')))
    matches = [p for p in get(f"commits/{current['head_sha']}/pulls?per_page=100") if trusted(p)]
    if len(matches) != 1:
        return None
    pr = matches[0]
    compose = document(get, 'contents/compose.json?ref=delivery%2Fportainer%2Fbase-test')
    services = set(compose['services'])
    pg_test = services == {'base', 'base-pg', 'base-pg-init'}
    if services != {'base'} and not pg_test:
        raise ValueError('unexpected Base TEST service set')
    svc = compose['services']['base']
    tag, source, image = (svc['labels']['io.bonzar.craft.release'],
                          svc['labels']['io.bonzar.craft.source'], svc['image'])
    if (not TAG.fullmatch(tag) or not IMAGE.fullmatch(image) or source != pr['merge_commit_sha']
            or pr['title'] != 'chore(main): release assertion-memory ' + tag.split('-v')[-1]):
        return None
    if pg_test:
        config = [item for item in svc.get('environment', [])
                  if isinstance(item, str) and item.split('=', 1)[0] == 'ASSERTION_RUNTIME_CONFIG']
        if config != ['ASSERTION_RUNTIME_CONFIG=/run/craft-base-settings.json']:
            raise ValueError('expected one protected Base TEST runtime config')
        mounts = svc.get('volumes', [])
        for mount in mounts:
            mount_source = mount.get('source', '') if isinstance(mount, dict) else mount.split(':', 1)[0]
            normalized = posixpath.normpath(mount_source)
            if normalized.startswith('/run/craft-runtime/') and not normalized.startswith('/run/craft-runtime/test/'):
                raise ValueError('foreign stage Base TEST mount')
        for target in (*PG_TEST_BINDS, '/run/craft-base-postgres', '/run/craft-pg75-test'):
            matches = [mount for mount in mounts
                       if (isinstance(mount, dict) and mount.get('target') == target)
                       or (isinstance(mount, str) and target in mount.split(':')[1:2])]
            if len(matches) != 1:
                raise ValueError('expected one protected Base TEST mount: ' + target)
        advance(json.dumps(compose, sort_keys=True, separators=(',', ':')).encode(),
                'base', tag, source, image, pg75_test=True)
    release = get(f'releases/tags/{tag}')
    if (release.get('tag_name') != tag or release.get('target_commitish') != source
            or release.get('immutable') is not True or release.get('draft') is not False
            or release.get('prerelease') is not False or not release.get('published_at')
            or type(release.get('id')) is not int or release['id'] <= 0):
        raise ValueError('expected one published immutable Base release')
    return dict(qualified='true', release_tag=tag, release_id=release['id'],
                source_sha=source, image=image, upstream_run=current['id'],
                upstream_attempt=current['run_attempt'])

def main():
    if (os.environ.get('GITHUB_REPOSITORY'), os.environ.get('GITHUB_REF'),
        os.environ.get('GITHUB_REF_PROTECTED'), os.environ.get('GITHUB_EVENT_NAME')) != (
        REPO, 'refs/heads/main', 'true', 'workflow_run'):
        raise SystemExit('expected protected default branch workflow_run')
    with open(os.environ['GITHUB_EVENT_PATH']) as f:
        out = qualify(json.load(f)['workflow_run'])
    if out:
        print(json.dumps(out,sort_keys=True,separators=(',',':')))


if __name__ == '__main__':main()
