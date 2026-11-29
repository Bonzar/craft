from dataclasses import replace
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from bind_pair import Binding
from receiver_pair_port import Request, Terminal, activate_pair
from update_pair import Pair


class ProtectedFixture:
    def __init__(self):
        self.test=None
        self.selected=[]
        self.auth=True
        self.seen=set()
    def verify_base(self, request, binding): return True
    def verify_visual(self, request, binding): return self.auth
    def approve_pair(self, request): return True
    def verified_test(self, request): return self.test
    def scope_root(self, lane): return Path('/fictional')/lane
    def reserve_once(self, request):
        if request in self.seen: return False
        self.seen.add(request)
        return True
    def activate(self, root, pair, **unused):
        self.selected.append((root.name,pair.name))
        return root/pair.name


class AdjacentPort(TestCase):
    def test_wrong_test_and_missing_visual_never_start_then_exact_pair_advances(self):
        p=Pair('a'*40,'b'*64,'c'*40,'d'*64,'e'*64,'f'*64)
        binding=Binding(p,'base','3','1'*64,'visual','4','2'*64,{'lane':'test'})
        request=Request('test','17','1','3','4','1'*64,'2'*64,p.name)
        prod=replace(request,lane='prod')
        pb=replace(binding,inputs={'lane':'prod'})
        f=ProtectedFixture()
        with patch('receiver_pair_port.update',side_effect=f.activate):
            f.auth=False
            with self.assertRaises(ValueError):
                activate_pair(binding,request,controller=f,supervisor=None)
            f.auth=True
            f.test=Terminal(replace(request,run='18'),p.name)
            with self.assertRaises(ValueError):
                activate_pair(pb,prod,controller=f,supervisor=None)
            self.assertEqual(f.selected,[])
            f.test=activate_pair(binding,request,controller=f,supervisor=None)
            self.assertEqual(activate_pair(pb,prod,controller=f,supervisor=None),Terminal(prod,p.name))
            with self.assertRaises(ValueError):
                activate_pair(pb,prod,controller=f,supervisor=None)
            self.assertEqual(f.selected,[('test',p.name),('prod',p.name)])
