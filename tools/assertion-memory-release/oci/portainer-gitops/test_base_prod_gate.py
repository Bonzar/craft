"""Offline protection, reviewer, immutable pin and writer-scope checks."""
from copy import deepcopy
import json
import subprocess
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from base_prod_gate import ENV, REF, active_attempt, active_writer_attempt, approval, authorize_pin, challenge, describe, policy, push_exact_prod_parent, write

ENV_PATH = 'environments/'+ENV
RUN = '1234'
TAG = 'assertion-memory-v9.2.13'
SOURCE = 'a'*40
IMAGE = 'ghcr.io/bonzar/assertion-memory@sha256:'+'b'*64
RECEIPT = 'sha256:'+'c'*64
CONFIG = 'sha256:'+'d'*64
ARGS = RUN,TAG,'22',SOURCE,IMAGE,RECEIPT,CONFIG
GATE = dict(environment=42,reviewers=[123],prevent_self_review=False)


def cfg(tag=TAG, source=SOURCE, image=IMAGE, service='base'):
    return json.dumps({'services':{service:{'image':image,
        'labels':{'io.bonzar.craft.release':tag,'io.bonzar.craft.source':source},
        'environment':{'UNCHANGED':'true'},'volumes':['base:/data']}}}).encode()


TEST = '1'*40,cfg()
PROD = '2'*40,cfg('assertion-memory-v9.2.2')


class BaseProdGateTest(unittest.TestCase):
    def test_required_reviewer_no_admin_bypass_exact_main(self):
        env=dict(name=ENV,id=42,can_admins_bypass=False,
                 deployment_branch_policy=dict(protected_branches=False,custom_branch_policies=True),
                 protection_rules=[dict(type='required_reviewers',prevent_self_review=False,
                     reviewers=[dict(type='User',reviewer={'id':123})])])
        paths={ENV_PATH:env,'branches/main':dict(protected=True),
               ENV_PATH+'/deployment-branch-policies?per_page=100':
                   dict(total_count=1,branch_policies=[dict(name='main',type='branch')])}
        self.assertEqual(policy(paths.__getitem__),GATE)
        for env_change, branch in [
            ({'can_admins_bypass':True},'main'),({'can_admins_bypass':None},'main'),
            ({'protection_rules':[]},'main'),({'name':'some-review'},'main'),({},'release/*')]:
            with self.subTest(env_change=env_change, branch=branch):
                modified=deepcopy(paths)
                modified[ENV_PATH].update(env_change)
                modified[ENV_PATH+'/deployment-branch-policies?per_page=100']['branch_policies'][0]['name']=branch
                with self.assertRaises(ValueError):policy(modified.__getitem__)

    def test_exact_base_test_and_approval_comment(self):
        pin=describe(*ARGS, TEST, PROD, GATE)
        comment=challenge(pin)
        approved=dict(user=dict(id=123),state='approved',comment=comment,
                      environments=[dict(id=42,name=ENV)])
        approval(lambda _: [approved], RUN,GATE,comment)
        for item in [[],[approved,approved],[approved|{'comment':'approved'}],
                     [approved|{'state':'rejected'}],[approved|{'user':{'id':0}}],
                     [approved|{'environments':[dict(id=501,name=ENV)]}]]:
            with self.subTest(item=item):
                with self.assertRaises(ValueError):approval(lambda _: item,RUN,GATE,comment)
        for invalid in [('1'*40,cfg(service='visual')),
                        ('1'*40,cfg(image='ghcr.io/bonzar/assertion-memory@sha256:'+'d'*64)),
                        ('1'*40,cfg(source='e'*40)),
                        ('1'*40,cfg(tag='assertion-memory-v9.2.10'))]:
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):describe(*ARGS,invalid,PROD,GATE)
        self.assertNotEqual(challenge(pin|{'test_tip':'9'*40}),comment)
        self.assertNotEqual(challenge(pin|{'run':'1235'}),comment)

    def test_no_write_for_drift_and_only_base_prod_on_match(self):
        before=describe(*ARGS,TEST,PROD,GATE)
        for changed in ({'test_tip':'f'*40},{'prod_tip':'a'*40},{'config':'sha256:'+'0'*64},
                        {'receipt':'sha256:'+'f'*64},{'policy':GATE|{'reviewers':[42]}}):
            with self.subTest(changed=changed), patch('base_prod_gate.observe',return_value=before|changed), \
                    patch('base_prod_gate.git_at') as git:
                with self.assertRaises(ValueError):write('/unused',before,ARGS)
                git.assert_not_called()
        newtip='3'*40
        cases=iter([PROD,TEST,TEST,PROD,(newtip,b'not-used')])
        def mock_git(root,*args):
            if args==('rev-parse','HEAD'):return (newtip+'\n').encode()
            if args==('rev-list','--parents','-n','1','HEAD'):
                return (newtip+' '+PROD[0]+'\n').encode()
            return b''
        with tempfile.TemporaryDirectory() as root, patch('base_prod_gate.observe',return_value=before),\
                patch('base_prod_gate.approval') as reviewed, patch('base_prod_gate.policy',return_value=GATE),\
                patch('base_prod_gate.snapshot',side_effect=lambda *_:next(cases)),\
                patch('base_prod_gate.git_at',side_effect=mock_git) as git:
            write(root,before,ARGS)
            self.assertEqual(reviewed.call_count,2)
            pushes=[a.args for a in git.call_args_list if a.args[1]=='push']
            self.assertEqual(len(pushes),1)
            self.assertEqual(pushes[0][2:],('--porcelain',f'--force-with-lease={REF["prod"]}:{PROD[0]}',
                                           'https://github.com/Bonzar/craft.git','HEAD:'+REF['prod']))
            with open(root+'/compose.json') as file:
                out=json.load(file)['services']['base']
            self.assertEqual(out['environment'],{'UNCHANGED':'true'})
            self.assertEqual(out['volumes'],['base:/data'])

    def test_exact_destination_lease_denies_rewind_and_only_permits_fast_forward_child(self):
        def git(root,*args):
            return subprocess.check_output(['git','-C',str(root),*args],stderr=subprocess.DEVNULL).decode().strip()

        with tempfile.TemporaryDirectory() as tmp:
            root,remote=Path(tmp)/'writer',Path(tmp)/'remote.git'
            root.mkdir()
            remote.mkdir()
            git(root,'init','-q')
            git(remote,'init','--bare','-q')
            git(remote,'config','receive.denyNonFastForwards','true')
            git(root,'config','user.name','Fixture')
            git(root,'config','user.email','fixture@example.test')
            git(root,'config','commit.gpgsign','false')
            ref=REF['prod']
            git(root,'commit','--allow-empty','-qm','ancestor')
            ancestor=git(root,'rev-parse','HEAD')
            git(root,'commit','--allow-empty','-qm','expected')
            expected=git(root,'rev-parse','HEAD')
            git(root,'commit','--allow-empty','-qm','candidate')
            candidate=git(root,'rev-parse','HEAD')
            with patch('base_prod_gate.REMOTE',str(remote)):
                git(root,'push','-q',str(remote),ancestor+':'+ref)
                # Without the exact lease, candidate is an ordinary FF from
                # ancestor and would replace state different from the claim.
                git(root,'push','--dry-run',str(remote),'HEAD:'+ref)
                with self.assertRaises(subprocess.CalledProcessError):
                    push_exact_prod_parent(str(root),expected)
                self.assertEqual(git(remote,'rev-parse',ref),ancestor)
                git(root,'push','-q',str(remote),expected+':'+ref)
                git(root,'checkout','-q','--detach',expected)
                git(root,'commit','--allow-empty','-qm','concurrent')
                advanced=git(root,'rev-parse','HEAD')
                git(root,'push','-q',str(remote),advanced+':'+ref)
                git(root,'checkout','-q','--detach',candidate)
                with self.assertRaises(subprocess.CalledProcessError):
                    push_exact_prod_parent(str(root),expected)
                self.assertEqual(git(remote,'rev-parse',ref),advanced)
                # Restore only the disposable fixture for the success control.
                git(remote,'update-ref',ref,expected,advanced)
                with self.assertRaisesRegex(ValueError,'one exact fast-forward child'):
                    push_exact_prod_parent(str(root),ancestor)
                push_exact_prod_parent(str(root),expected)
                self.assertEqual(git(remote,'rev-parse',ref),candidate)

    def test_waiting_gate_job_does_not_reserve_test_writer_mutex_or_have_write_permission(self):
        root=Path(__file__).resolve().parents[4]
        workflow=(root/'.github/workflows/base-prod-gitops.yml').read_text()
        approval_job,writer=workflow.split('  authorize_base_prod:\n',1)[1].split('  promote_base_prod:\n',1)
        self.assertIn('environment: configured-release-base-prod',approval_job)
        self.assertIn('contents: read',approval_job)
        self.assertNotIn('contents: write',approval_job)
        self.assertNotIn('concurrency:',approval_job)
        self.assertNotIn(' apply ',approval_job)
        self.assertIn("needs.authorize_base_prod.result == 'success'",writer)
        self.assertNotIn('always()',writer)
        self.assertIn('needs.authorize_base_prod.outputs.pin == needs.prepare_base_prod.outputs.pin',writer)
        self.assertIn("github.run_attempt == '1'",approval_job)
        self.assertNotIn("github.run_attempt == '1'",writer)
        self.assertIn('group: craft-base-gitops',writer)
        self.assertEqual(workflow.count('contents: write'),1)
        release=(root/'.github/workflows/release-please.yml').read_text()
        replay=release.split('  replay_base_test:\n',1)[1]
        self.assertIn('group: craft-base-gitops',replay)
        deliver=(root/'.github/workflows/release-craft-service.yml').read_text().split('  deliver_test_git:\n',1)[1]
        self.assertIn("'craft-base-gitops'",deliver)

    def test_waiting_older_prod_does_not_drop_next_signed_test_under_pending_replacement(self):
        root=Path(__file__).resolve().parents[4]
        workflow=(root/'.github/workflows/base-prod-gitops.yml').read_text()
        review,writer=workflow.split('  authorize_base_prod:\n',1)[1].split('  promote_base_prod:\n',1)
        delivery=(root/'.github/workflows/release-craft-service.yml').read_text().split('  deliver_test_git:\n',1)[1]
        hooks=workflow.split('permissions: {}',1)[0]
        self.assertIn('workflows: ["Release Please"]',hooks)
        self.assertIn('types: [completed]',hooks)
        self.assertIn("github.event_name == 'workflow_run'",review)
        self.assertIn("github.event_name == 'workflow_run'",writer)
        self.assertIn('needs: [prepare_base_prod, authorize_base_prod]',writer)
        self.assertIn("needs.authorize_base_prod.result == 'success'",writer)
        self.assertIn("needs.promote.result == 'success'",delivery)
        self.assertIn("'craft-base-gitops'",delivery)

        # GitHub's default group has one running and one pending member. A new
        # arrival replaces its existing pending member, but a job not admitted
        # to the group (including review-only) is not a member at all.
        def arrival(running,pending,name,in_group):
            if not in_group:return running,pending,None
            if running is None:return name,pending,None
            return running,name,pending

        gate_uses_group='concurrency:' in review
        running,pending,_=arrival(None,None,'old-waits-for-owner',gate_uses_group)
        running,pending,dropped=arrival(running,pending,'newer-signed-test-1',True)
        self.assertEqual((running,pending,dropped),('newer-signed-test-1',None,None))
        self.assertEqual(arrival(running,pending,'newer-signed-test-2',True),
                         ('newer-signed-test-1','newer-signed-test-2',None))
        # Counterfactual legacy behavior actually demonstrates the drop.
        old,pending,_=arrival(None,None,'old-waits-for-owner',True)
        old,pending,_=arrival(old,pending,'newer-signed-test-1',True)
        self.assertEqual(arrival(old,pending,'newer-signed-test-2',True)[2],
                         'newer-signed-test-1')

    def test_late_approved_older_pin_cannot_overwrite_newer_prod(self):
        older=describe(*ARGS,TEST,PROD,GATE)
        comment=challenge(older)
        approved=dict(user=dict(id=123),state='approved',comment=comment,
                      environments=[dict(id=42,name=ENV)])
        approval(lambda _: [approved],RUN,GATE,comment)  # genuine but late
        newer_prod=('4'*40,cfg('assertion-memory-v9.2.14','e'*40,
                               'ghcr.io/bonzar/assertion-memory@sha256:'+'f'*64))
        # Even a fresh prepare pinned against current refs cannot qualify an
        # older image after a newer PROD release, with TEST left on old.
        with self.assertRaisesRegex(ValueError,'refuses release downgrade'):
            describe(*ARGS,TEST,newer_prod,GATE)
        # Simulate changed expected refs after authorization as a separate CAS
        # check, including when rollout versions otherwise remain compatible.
        for changed in (dict(prod_tip=newer_prod[0]),dict(test_tip='7'*40,prod_tip=newer_prod[0])):
            with self.subTest(changed=changed),patch('base_prod_gate.observe',return_value=older|changed), \
                    patch('base_prod_gate.git_at') as git,patch('base_prod_gate.snapshot') as snap:
                with self.assertRaisesRegex(ValueError,'drifted after review'):
                    write('/unused',older,ARGS)
                git.assert_not_called()
                snap.assert_not_called()

    def test_authorization_uses_same_active_run_environment_reviewer_and_comment(self):
        before=describe(*ARGS,TEST,PROD,GATE)
        metadata=dict(id=int(RUN),head_sha=SOURCE,head_branch='main',path='.github/workflows/base-prod-gitops.yml',
                      event='workflow_run',run_attempt=1,status='in_progress')
        env=dict(name=ENV,id=42,can_admins_bypass=False,
                 deployment_branch_policy=dict(protected_branches=False,custom_branch_policies=True),
                 protection_rules=[dict(type='required_reviewers',prevent_self_review=False,
                     reviewers=[dict(type='User',reviewer={'id':123})])])
        row=dict(user=dict(id=123),state='approved',comment=challenge(before),environments=[dict(id=42,name=ENV)])
        origin=f'actions/runs/{RUN}'
        data={origin:metadata,origin+'/approvals':[row],ENV_PATH:env,'branches/main':dict(protected=True),
              ENV_PATH+'/deployment-branch-policies?per_page=100':dict(total_count=1,branch_policies=[dict(name='main',type='branch')])}
        self.assertEqual(json.loads(authorize_pin(data.__getitem__,before,RUN,SOURCE)),before)
        for variant in (dict(status='waiting'),dict(status='completed'),dict(run_attempt=2),
                        dict(head_sha='f'*40),dict(event='workflow_dispatch'),dict(id='other'),dict(path='other')):
            with self.subTest(variant=variant),self.assertRaises(ValueError):
                authorize_pin((data|{origin:metadata|variant}).__getitem__,before,RUN,SOURCE)
        for variant in ([],[row|{'state':'rejected'}],[row|{'comment':challenge(before|{'test_tip':'a'*40})}],
                        [row|{'environments':[dict(id=99,name=ENV)]}],[row|{'user':{'id':432}}]):
            with self.subTest(variant=variant),self.assertRaises(ValueError):
                authorize_pin((data|{origin+'/approvals':variant}).__getitem__,before,RUN,SOURCE)
        with self.assertRaises(ValueError):
            authorize_pin(data.__getitem__,before|{'run':'5678'},RUN,SOURCE)

    def test_only_the_approved_writer_can_retry_on_the_same_active_run(self):
        origin=f'actions/runs/{RUN}'
        metadata=dict(id=int(RUN),head_sha=SOURCE,head_branch='main',path='.github/workflows/base-prod-gitops.yml',
                      event='workflow_run',run_attempt=2,status='in_progress')
        job=dict(run_id=int(RUN),run_attempt=1,head_sha=SOURCE,status='completed')
        approved=job|dict(name='authorize_base_prod',conclusion='success')
        writer=job|dict(name='promote_base_prod',conclusion='failure')
        jobs_path=origin+'/attempts/1/jobs?per_page=100'
        data={origin:metadata,jobs_path:dict(total_count=2,jobs=[approved,writer])}
        active_writer_attempt(data.__getitem__,RUN,SOURCE,'2')
        for change in (dict(status='completed'),dict(run_attempt=3),dict(head_sha='f'*40)):
            with self.subTest(change=change),self.assertRaises(ValueError):
                active_writer_attempt((data|{origin:metadata|change}).__getitem__,RUN,SOURCE,'2')
        for rows in ([writer],[approved,writer,writer],[approved|{'conclusion':'skipped'},writer],
                     [approved,writer|{'run_attempt':2}],[approved,writer|{'conclusion':'cancelled'}],
                     [approved,writer|{'conclusion':'success'}],[approved,writer|{'conclusion':'skipped'}]):
            with self.subTest(rows=rows),self.assertRaises(ValueError):
                active_writer_attempt((data|{jobs_path:dict(total_count=len(rows),jobs=rows)}).__getitem__,
                                      RUN,SOURCE,'2')

    def test_writer_fences_late_ref_race_cancellation_and_retracted_approval_before_push(self):
        before=describe(*ARGS,TEST,PROD,GATE)
        for mode in ('test_race','prod_race','cancelled','approval_retracted'):
            with self.subTest(mode=mode),tempfile.TemporaryDirectory() as root:
                last_test=('8'*40,TEST[1]) if mode=='test_race' else TEST
                last_prod=('7'*40,PROD[1]) if mode=='prod_race' else PROD
                def active():
                    if mode=='cancelled':
                        active_attempt(lambda _: {'id':int(RUN),'status':'completed'},RUN,SOURCE,'1')
                verdicts=[None, ValueError('approval no longer valid')] if mode=='approval_retracted' else [None]*2
                with patch('base_prod_gate.observe',return_value=before),patch('base_prod_gate.approval',side_effect=verdicts), \
                        patch('base_prod_gate.policy',return_value=GATE), \
                        patch('base_prod_gate.snapshot',side_effect=[PROD,TEST,last_test,last_prod]), \
                        patch('base_prod_gate.git_at') as git:
                    with self.assertRaises(ValueError):
                        write(root,before,ARGS,check_active=active)
                    self.assertFalse(any(call.args[1]=='push' for call in git.call_args_list))

if __name__=='__main__':
    unittest.main()
