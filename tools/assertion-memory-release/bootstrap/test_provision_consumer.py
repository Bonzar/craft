from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import os

from provision_consumer import DIRECTORY, prepare_new_vm
from bind_pair import Binding
from receiver_pair_port import FreshHost, Request, Terminal, activate_pair
from test_receiver_pair_port import ProtectedFixture
from update_pair import Pair


class FreshVM(TestCase):
    def test_publishes_fixed_templates_before_managed_activation(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            conf=root/'trusted-templates'; conf.mkdir(mode=0o700)
            spec=dict(service_user='nobody',pair_root=str(root/'pair'),
                      base_state_dir=str(root/'state'),controller_root=str(root/'controller'),
                      python='/usr/bin/python3',runtime_environment=str(root/'refs.json'),
                      base_browser_port=8891,base_private_port=8893,visual_port=8829)
            pair=Pair('a'*40,'b'*64,'c'*40,'d'*64,'e'*64,'f'*64)
            binding=Binding(pair,'base','3','1'*64,'visual','4','2'*64,{'lane':'test'})
            request=Request('test','17','1','3','4','1'*64,'2'*64,pair.name)
            calls=[]
            def admitted_update(target, identity, *, inputs, supervisor):
                calls.append(identity)
                self.assertEqual(target,root/'pair')
                self.assertTrue((target/'deploy.lock').is_file())
                self.assertFalse((root/'state').exists())
                bundle=conf/DIRECTORY
                unit=(bundle/'assertion-memory-pair.service').read_text()
                proxy=(bundle/'assertion-memory-pair-locations.conf').read_text()
                self.assertIn('supervisor_pair.py',unit)
                self.assertIn('location = /visual',proxy)
                self.assertIn('proxy_buffering off;',proxy)
                self.assertNotIn('8893',proxy)
                return target/identity.name
            class FixedFixtureReceiver(ProtectedFixture):
                def scope_root(self, lane): return root/'pair'
                def activate_new_host(self, spec, binding, request, *, bundle):
                    # No local UID-switch authority: model the verified
                    # mount and declared runtime identity independently.
                    with patch('provision_consumer.pwd.getpwnam') as account, \
                            patch('provision_consumer.InstalledTemplates.install_pair_templates') as installed:
                        account.return_value.pw_uid=os.geteuid()
                        installed.side_effect=lambda files: self.check(bundle,files)
                        return activate_pair(binding,request,controller=self,supervisor=None,
                                             fresh=FreshHost(spec,bundle,0))
                @staticmethod
                def check(bundle, files):
                    for name,data in files.items():
                        assert (bundle/name).read_text()==data
            receiver=FixedFixtureReceiver()
            with patch('new_host.update',side_effect=admitted_update):
                self.assertEqual(prepare_new_vm(spec,binding,request,owned_config_root=conf,receiver=receiver),
                                 Terminal(request,pair.name))
                with self.assertRaises(ValueError):
                    prepare_new_vm(spec,binding,request,owned_config_root=conf,receiver=receiver)
            self.assertEqual(calls,[pair])
