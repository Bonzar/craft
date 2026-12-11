import copy,json,os,subprocess,sys,tempfile,unittest
from pathlib import Path
from advance import advance
from bootstrap import configure

HERE=Path(__file__).parent
IMAGE=lambda product,n:'ghcr.io/bonzar/assertion-memory'+('-visual' if product=='visual' else '')+'@sha256:'+n*64
SOURCE='a'*40
def spec(product):
    pkg='assertion-memory'+('-visual' if product=='visual' else '')
    return dict(services={product:dict(image=IMAGE(product,'1'),labels={
        'io.bonzar.craft.release':pkg+'-v1.0.0','io.bonzar.craft.source':'2'*40},
        environment={'PRIVATE_BINDING':'${PRIVATE_BINDING}'})})

class Portainer:
    def __init__(self):
        self.stacks=[]
        self.posts=[]
        self.sources=[]
    def __call__(self,verb,path,body=None):
        if (verb,path)==('GET','/endpoints'):return [{'Id':4,'URL':'unix:///var/run/docker.sock'}]
        if (verb,path)==('GET','/gitops/sources?type=git'):return copy.deepcopy(self.sources)
        if (verb,path)==('POST','/gitops/sources/git'):
            self.sources.append(dict(id=9,name=body['name'],url=body['url'],interval=body['interval']))
            return {'id':9}
        if (verb,path)==('GET','/stacks'):return copy.deepcopy(self.stacks)
        if verb=='GET' and path.startswith('/stacks/'):
            return copy.deepcopy(self.stacks[int(path.rsplit('/',1)[1])-1])
        if (verb,path)==('POST','/stacks/create/standalone/repository?endpointId=4'):
            self.posts.append(body)
            s=dict(Id=len(self.stacks)+1,Name=body['Name'],EndpointId=4,Env=body['Env'],AutoUpdate={'Interval':self.sources[0]['interval']},GitSourceId=body['SourceID'],
                   GitConfig={'URL':self.sources[0]['url'],'ConfigFilePath':body['ComposeFile'],
                              'ReferenceName':body['RepositoryReferenceName']})
            self.stacks.append(s)
            return s
        raise AssertionError('unexpected API call')

class GitOps(unittest.TestCase):
    def test_create_and_repeat_does_not_change_other_stacks(self):
        p=Portainer()
        cfg={'base':{'PRIVATE_BINDING':'runtime-test-only'},'visual':{}}
        r=configure(p,cfg)
        self.assertEqual(r['created'],2)
        self.assertEqual(configure(p,cfg)['created'],0)
        self.assertEqual([x['RepositoryReferenceName'] for x in p.posts],
                         ['refs/heads/delivery/portainer/base-test','refs/heads/delivery/portainer/visual-test'])
        self.assertTrue(all(x['SourceID']==9 for x in p.posts))
        self.assertEqual(p.sources[0]['interval'],'5m')

    def test_prod_explicit_reuses_source_but_never_test_refs_or_settings(self):
        p=Portainer()
        test={'base':{'PRIVATE_BINDING':'runtime-test-only'},'visual':{}}
        prod={'base':{'PRIVATE_BINDING':'runtime-prod-only'},'visual':{}}
        self.assertEqual(configure(p,test)['stacks'],2)
        before=copy.deepcopy(p.stacks)
        self.assertEqual(configure(p,test,prod=prod)['created'],2)
        self.assertEqual(configure(p,test,prod=prod)['created'],0)
        self.assertEqual(p.stacks[:2],before)
        self.assertEqual([s['Name'] for s in p.posts[-2:]],['craft-base-prod','craft-visual-prod'])
        self.assertEqual([s['RepositoryReferenceName'] for s in p.posts[-2:]],
            ['refs/heads/delivery/portainer/base-prod','refs/heads/delivery/portainer/visual-prod'])
        self.assertEqual(len(p.sources),1)
        self.assertEqual(p.posts[-2]['Env'],[{'name':'PRIVATE_BINDING','value':'runtime-prod-only'}])
        self.assertEqual(configure(p,test)['stacks'],2)
        self.assertEqual(len(p.posts),4)
        independent=Portainer()
        self.assertEqual(configure(independent,None,prod=prod)['stacks'],2)
        self.assertEqual([s['Name'] for s in independent.posts],['craft-base-prod','craft-visual-prod'])

    def test_legacy_or_wrong_ref_is_not_overwritten(self):
        p=Portainer()
        p.stacks.append(dict(Id=1,Name='craft-visual-test',EndpointId=4))
        with self.assertRaises(ValueError):configure(p,{'base':{},'visual':{}})
        self.assertEqual(p.posts,[])

    def test_exact_release_cannot_change_existing_digest(self):
        raw=json.dumps(spec('base')).encode()
        with self.assertRaises(ValueError):advance(raw,'base','assertion-memory-v1.0.0',SOURCE,IMAGE('base','f'))
        with self.assertRaises(ValueError):advance(raw,'base','assertion-memory-v1.0.1',SOURCE,IMAGE('visual','f'))

    def test_entrypoint_advances_one_branch_then_repeats_without_commit(self):
        with tempfile.TemporaryDirectory() as d:
            base=Path(d)/'origin'; checkout=Path(d)/'checkout'
            def cmd(*args,ok=True):
                out=subprocess.run(args,capture_output=True,check=ok)
                return out.stdout.strip()
            cmd('git','init','-q','--bare',str(base)); cmd('git','init','-q',str(checkout))
            def git(*args):return cmd('git','-C',str(checkout),*args)
            def remote(*args):return cmd('git','--git-dir',str(base),*args)
            git('config','user.name','Local fixture');git('config','user.email','fixture@example.invalid')
            for product in ('base','visual'):
                (checkout/'compose.json').write_text(json.dumps(spec(product)))
                git('add','compose.json');git('commit','-qm',product)
                git('push','-q',str(base),'HEAD:refs/heads/delivery/portainer/'+product+'-test')
            old=remote('rev-parse','delivery/portainer/visual-test')
            cli=[sys.executable,'-B',str(HERE/'advance.py'),'base','assertion-memory-v1.0.1',SOURCE,IMAGE('base','f'),'--remote',str(base)]
            self.assertIn(b'advanced',cmd(*cli))
            current=remote('rev-parse','delivery/portainer/base-test')
            self.assertIn(b'already at',cmd(*cli))
            self.assertEqual(current,remote('rev-parse','delivery/portainer/base-test'))
            self.assertEqual(old,remote('rev-parse','delivery/portainer/visual-test'))
            m=json.loads(remote('show','delivery/portainer/base-test:compose.json'))
            self.assertEqual(m['services']['base']['image'],IMAGE('base','f'))
            self.assertEqual(m['services']['base']['environment'],{'PRIVATE_BINDING':'${PRIVATE_BINDING}'})

            git('push','-q',str(base),'HEAD:refs/heads/delivery/portainer/visual-prod')
            old_prod=remote('rev-parse','delivery/portainer/visual-prod')
            visual=[sys.executable,'-B',str(HERE/'advance.py'),'visual','assertion-memory-visual-v1.0.1',SOURCE,IMAGE('visual','a'),'--remote',str(base)]
            prod=[sys.executable,'-B',str(HERE/'advance-visual-prod.py'),*visual[4:]]
            self.assertNotEqual(subprocess.run(prod,capture_output=True).returncode,0)
            self.assertEqual(old_prod,remote('rev-parse','delivery/portainer/visual-prod'))
            self.assertNotEqual(subprocess.run(cli+['--stage','prod'],capture_output=True).returncode,0)
            self.assertIn(b'advanced',cmd(*visual))
            new_test=remote('rev-parse','delivery/portainer/visual-test')
            self.assertIn(b'advanced',cmd(*prod))
            self.assertEqual(new_test,remote('rev-parse','delivery/portainer/visual-test'))
            new_prod=remote('rev-parse','delivery/portainer/visual-prod')
            self.assertIn(b'already at',cmd(*prod))
            self.assertEqual(new_prod,remote('rev-parse','delivery/portainer/visual-prod'))
            self.assertEqual(current,remote('rev-parse','delivery/portainer/base-test'))

    def test_visual_prod_needs_runtime_asset_bytes_not_only_an_http_200(self):
        import hashlib
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            body=b'actual immutable javascript'
            (root/'asset').write_bytes(body)
            manifest=json.dumps({'assets/index-fixture.js':hashlib.sha256(body).hexdigest()}).encode()
            (root/'manifest').write_bytes(manifest)
            ref=hashlib.sha256(manifest).hexdigest()
            tag='assertion-memory-visual-v7.3.1'
            (root/'entry').write_text(f'<script src="/visual/{ref}/assets/index-fixture.js"></script>{tag}')
            docker=root/'docker'
            docker.write_text('#!/bin/bash\ncase "$1" in\n pull|rm) :;;\n create) echo fixture;;\n cp) cp "$FIXTURE/manifest" "$4";;\n *) exit 1;;\nesac\n')
            curl=root/'curl'
            curl.write_text('#!/bin/bash\ncase "${@: -3:1}" in\n */visual) cp "$FIXTURE/entry" "${@: -1}";;\n */assets/index-fixture.js) cp "$FIXTURE/asset" "${@: -1}";;\n *) exit 1;;\nesac\n')
            sleep=root/'sleep'
            sleep.write_text('#!/bin/bash\nexit 8\n')
            for tool in (docker,curl,sleep):tool.chmod(0o700)
            env=os.environ|dict(PATH=d+os.pathsep+os.environ['PATH'],FIXTURE=d,
                                VISUAL_TEST_ORIGIN='https://test.fixture.apigw.yandexcloud.net',
                                IMAGE=IMAGE('visual','f'),RELEASE_TAG=tag)
            cli=['bash',str(HERE/'verify-visual-test-live.sh')]
            self.assertEqual(subprocess.run(cli,env=env,capture_output=True).returncode,0)
            (root/'asset').write_bytes(b'different asset')
            self.assertNotEqual(subprocess.run(cli,env=env,capture_output=True).returncode,0)
            (root/'asset').write_bytes(body)
            (root/'entry').write_text('<html>Old Visual</html>')
            self.assertNotEqual(subprocess.run(cli,env=env,capture_output=True).returncode,0)
