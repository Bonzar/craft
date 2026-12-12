from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from base_prod_dispatch import WORKFLOW, authorization, original_delivery, write
from test_base_prod_gate import ARGS, GATE, IMAGE, PROD, RUN, SOURCE, TAG, TEST

DELIVERY = dict(release_tag=TAG, release_id=22, source_sha=SOURCE, image=IMAGE)


class DispatchTests(unittest.TestCase):
    def test_only_active_first_dispatch_on_main_by_named_operator(self):
        exact = dict(id=int(RUN), head_sha=SOURCE, head_branch='main', path=WORKFLOW,
                     event='workflow_dispatch', status='in_progress', run_attempt=1,
                     actor={'id':123}, triggering_actor={'id':123})
        with patch('base_prod_dispatch.policy', return_value=GATE):
            self.assertEqual(authorization(lambda _: exact, RUN, SOURCE, '123'), GATE)
            variations = dict(event='workflow_run', head_sha='0'*40,
                              head_branch='other', status='completed', run_attempt=2,
                              path='.github/workflows/unrelated.yml', actor={'id':456},
                              triggering_actor={'id':456}, id=int(RUN)+1)
            for k,v in variations.items():
                with self.subTest(k=k), self.assertRaises(ValueError):
                    authorization(lambda _: exact|{k:v}, RUN, SOURCE, '123')
            with self.assertRaises(ValueError):
                authorization(lambda _: exact|{'actor':{'id':456},'triggering_actor':{'id':456}},
                              RUN, SOURCE, '456')

    def test_source_delivery_and_tag_cannot_be_substituted(self):
        with patch('base_prod_dispatch.qualify', return_value=DELIVERY):
            self.assertEqual(original_delivery(lambda _: {'id':42}, '42', TAG), DELIVERY)
            for run, tag in (('43',TAG),('42','assertion-memory-v9.2.14'),('x',TAG)):
                with self.assertRaises(ValueError):
                    original_delivery(lambda _: {'id':42}, run, tag)
        with patch('base_prod_dispatch.qualify',return_value=None),self.assertRaises(ValueError):
            original_delivery(lambda _: {'id':42},'42',TAG)

    def test_only_prod_writer_and_only_on_exact_fresh_pins(self):
        result = '3'*40
        for mode in ('ok','test_drift','prod_drift','policy_drift','release_drift','bad_image'):
            with self.subTest(mode=mode),tempfile.TemporaryDirectory() as root:
                snapshots=[TEST,PROD,TEST,PROD,(result,b'')]
                if mode=='test_drift':snapshots[2]=('4'*40,TEST[1])
                if mode=='prod_drift':snapshots[3]=('5'*40,PROD[1])
                auth=Mock(side_effect=[GATE,GATE if mode!='policy_drift' else GATE|{'reviewers':[777]}])
                delivered=Mock(side_effect=[
                    DELIVERY if mode!='bad_image' else DELIVERY|{'image':IMAGE+'a'},
                    DELIVERY if mode!='release_drift' else DELIVERY|{'release_id':23}])
                with patch('base_prod_dispatch.snapshot',side_effect=snapshots) as snap, \
                     patch('base_prod_dispatch.git_at',return_value=(result+'\n').encode()), \
                     patch('base_prod_dispatch.push_exact_prod_parent') as push:
                    if mode=='ok':
                        write(root,ARGS,auth,delivered)
                        push.assert_called_once_with(root,PROD[0])
                        svc=json.loads(Path(root,'compose.json').read_bytes())['services']['base']
                        self.assertEqual(svc['image'],IMAGE)
                        self.assertEqual(svc['environment'],{'UNCHANGED':'true'})
                        self.assertEqual(svc['volumes'],['base:/data'])
                        self.assertEqual(auth.call_count,2)
                    else:
                        with self.assertRaises(ValueError):
                            write(root,ARGS,auth,delivered)
                        push.assert_not_called()


if __name__ == '__main__':
    unittest.main()
