import base64
import copy
import importlib.util
import json
from pathlib import Path
import unittest

from advance import advance
from pg75_delivery_contract import PG_TEST_BINDS

spec = importlib.util.spec_from_file_location('qualify', Path(__file__).with_name('qualify_base_test.py'))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

class QualifyBaseProdTest(unittest.TestCase):
    def test_original_run_must_prove_the_exact_same_test_pin(self):
        head, source = 'a'*40, 'b'*40
        tag = 'assertion-memory-v7.3.1'
        image = 'ghcr.io/bonzar/assertion-memory@sha256:'+'c'*64
        repo = {'full_name':m.REPO}
        run = dict(id=7, run_attempt=1, path='.github/workflows/release-please.yml',
                   repository=repo, head_repository=repo, event='pull_request',
                   head_branch=m.BASE_BRANCH, head_sha=head, status='completed',
                   conclusion='success', created_at='2026-12-11T10:01:00Z')
        pr = dict(merged_at='2026-12-11T10:00:00Z', state='closed',
                  user={'login':'bonzar-craft-release[bot]'},
                  head={'ref':m.BASE_BRANCH,'sha':head,'repo':repo},
                  base={'ref':'main','repo':repo}, merge_commit_sha=source,
                  title='chore(main): release assertion-memory 7.3.1')
        pin = {'services':{'base':{'image':image,'labels':{
            'io.bonzar.craft.release':tag,'io.bonzar.craft.source':source}}}}
        run_path='actions/runs/7'
        jobs_path='actions/runs/7/attempts/1/jobs?per_page=100'
        prs_path=f'commits/{head}/pulls?per_page=100'
        pin_path='contents/compose.json?ref=delivery%2Fportainer%2Fbase-test'
        release_path=f'releases/tags/{tag}'
        fixture = {
            run_path: run,
            jobs_path: {'total_count':2,'jobs':[{'name':m.DELIVERY,'conclusion':'success'},
                                              {'name':'unrelated','conclusion':'skipped'}]},
            prs_path: [pr],
            pin_path: {'content':base64.b64encode(json.dumps(pin).encode()).decode()},
            release_path: {'id':9,'tag_name':tag,'target_commitish':source,'immutable':True,
                           'draft':False,'prerelease':False,'published_at':'2026-12-11'},
        }
        self.assertEqual(m.qualify(run,fixture.__getitem__),dict(
            qualified='true',release_tag=tag,release_id=9,source_sha=source,image=image,upstream_run=7,upstream_attempt=1))
        prepared = copy.deepcopy(pin)
        base = prepared['services']['base']
        base['labels']['io.bonzar.craft.release'] = 'assertion-memory-v7.3.0'
        base['environment'] = ['ASSERTION_RUNTIME_CONFIG=/run/craft-base-settings.json',
                               'ASSERTION_RUNTIME_EXPECT_STORAGE=postgresql']
        base['volumes'] = [
            dict(type='bind', target=target, source='/run/craft-runtime/test/base/'+relative,
                 read_only=True, bind={'create_host_path':False})
            for target, relative in PG_TEST_BINDS.items()]
        raw = advance(json.dumps(prepared).encode(), 'base', tag, source, image, pg75_test=True)
        pg_pin = json.loads(raw)

        def qualify_pin(raw_pin):
            return m.qualify(run, dict(fixture, **{pin_path: {
                'content':base64.b64encode(raw_pin).decode()}}).__getitem__)

        self.assertEqual(qualify_pin(raw), m.qualify(run, fixture.__getitem__))
        for name, mutate in (
            ('foreign service', lambda services: services.update(foreign=services['base-pg'])),
            ('init digest', lambda services: services['base-pg-init'].update(image=image[:-1]+'e')),
            ('foreign stage mount', lambda services: services['base']['volumes'][1].update(
                source='/run/craft-runtime/prod/base/release-proof')),
            ('extra PROD mount', lambda services: services['base']['volumes'].append(
                '/run/craft-runtime/test/../prod/base:/tmp/foreign:ro')),
            ('duplicate socket', lambda services: services['base']['volumes'].append(
                'foreign:/run/craft-base-postgres:ro')),
            ('duplicate config', lambda services: services['base']['environment'].append(
                'ASSERTION_RUNTIME_CONFIG=/tmp/other.json')),
        ):
            with self.subTest(pg_test=name):
                altered = copy.deepcopy(pg_pin)
                mutate(altered['services'])
                with self.assertRaises(ValueError):
                    qualify_pin(json.dumps(altered).encode())
        with self.assertRaisesRegex(ValueError, 'duplicate configuration key'):
            qualify_pin(raw.replace(b'"services":', b'"services": {}, "services":', 1))
        pg_pin['services']['base']['labels']['io.bonzar.craft.source'] = 'd'*40
        self.assertIsNone(qualify_pin(json.dumps(pg_pin).encode()))

        for path, field, changed in [
            (run_path, 'run_attempt', 2),
            (run_path, 'head_repository', {'full_name':'foreign/craft'}),
            (jobs_path,'jobs',[{'name':m.DELIVERY,'conclusion':'failure'},
                               {'name':'unrelated','conclusion':'skipped'}]),
            (prs_path,'user',{'login':'not-release-bot'}),
            (prs_path,'merge_commit_sha','d'*40),
            (prs_path,'merged_at','2026-12-11T10:04:00Z'),
        ]:
            with self.subTest(path=path, field=field):
                fake=copy.deepcopy(fixture)
                target=fake[path][0] if isinstance(fake[path],list) else fake[path]
                target[field]=changed
                self.assertIsNone(m.qualify(run,fake.__getitem__))
        fake=copy.deepcopy(fixture)
        fake[release_path]['immutable']=False
        with self.assertRaises(ValueError): m.qualify(run,fake.__getitem__)
        fake=copy.deepcopy(fixture)
        fake[run_path]['conclusion']='success'
        fake[jobs_path]['jobs'][1]['conclusion']='skipped'
        self.assertIsNotNone(m.qualify(run,fake.__getitem__))

        # GitHub may skip the already-delivered job during a later successful
        # attempt. Neither a missing first proof nor a real failure can qualify.
        replay = copy.deepcopy(fixture)
        event = dict(run,run_attempt=2,conclusion='success')
        replay[run_path] = event
        replay_path = 'actions/runs/7/attempts/2/jobs?per_page=100'
        replay[replay_path] = {'total_count':1,'jobs':[{'name':m.DELIVERY,'conclusion':'success'}]}
        replay[jobs_path]['jobs'][0]['conclusion']='failure'
        self.assertIsNotNone(m.qualify(event,replay.__getitem__))
        replay[jobs_path]['jobs'][0]['conclusion']='success'
        replay[replay_path] = {'total_count':1,'jobs':[{'name':m.DELIVERY,'conclusion':'skipped'}]}
        self.assertIsNotNone(m.qualify(event,replay.__getitem__))
        replay[jobs_path]['jobs'][0]['conclusion']='skipped'
        self.assertIsNone(m.qualify(event,replay.__getitem__))
        replay[jobs_path]['jobs'][0]['conclusion']='success'
        replay[replay_path]['jobs'][0]['conclusion']='failure'
        self.assertIsNone(m.qualify(event,replay.__getitem__))
