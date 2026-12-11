"""Offline protection, reviewer, immutable pin and writer-scope checks."""
from copy import deepcopy
import json
import tempfile
import unittest
from unittest.mock import patch

from base_prod_gate import ENV, REF, approval, challenge, describe, policy, write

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
            return b''
        with tempfile.TemporaryDirectory() as root, patch('base_prod_gate.observe',return_value=before),\
                patch('base_prod_gate.approval') as reviewed, patch('base_prod_gate.policy',return_value=GATE),\
                patch('base_prod_gate.snapshot',side_effect=lambda *_:next(cases)),\
                patch('base_prod_gate.git_at',side_effect=mock_git) as git:
            write(root,before,ARGS)
            reviewed.assert_called_once()
            pushes=[a.args for a in git.call_args_list if a.args[1]=='push']
            self.assertEqual(len(pushes),1)
            self.assertEqual(pushes[0][2:],('--porcelain','https://github.com/Bonzar/craft.git','HEAD:'+REF['prod']))
            with open(root+'/compose.json') as file:
                out=json.load(file)['services']['base']
            self.assertEqual(out['environment'],{'UNCHANGED':'true'})
            self.assertEqual(out['volumes'],['base:/data'])

if __name__=='__main__':
    unittest.main()
