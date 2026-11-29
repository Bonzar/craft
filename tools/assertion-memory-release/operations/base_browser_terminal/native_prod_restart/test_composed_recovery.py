from contextlib import nullcontext
from hashlib import sha256
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from compose_pinned_host_pair import _append_before_main, _transform_hook
from transform_settled_guard import _transform
from test_exact_adapters import load


class Recovery(TestCase):
    def test_existing_settlement_fence_still_guards_and_revalidates_restore(self):
        original=b"""def receive_restart_after_settlement():
    with fence_lock(False):
        verify_settled()
        run([*userctl(False), 'restart', *NEW], timeout=18)
        verify_settled()
def receive_start():
    return 'original first commissioning'
if __name__ == '__main__':
    raise AssertionError('fixture must not run main')
"""
        batch=Path('exact_guard_adapter.py').read_bytes()
        result=_append_before_main(_transform(original,sha256(original).hexdigest()),batch)
        trace=[]
        units=('assertion-production-deploy-mcp.service','assertion-production-deploy-graph.service')
        env={'__name__':'test_read_only','fence_lock':lambda x:nullcontext(),
             'verify_settled':lambda:trace.append('verified'),'NEW':units,
             'run':lambda argv,timeout:trace.append(tuple(argv[2:])),
             'userctl':lambda x:['systemctl','--user']}
        exec(result,env)
        env['_base_browser_sidecar_enabled']=lambda:True
        env['_base_browser_local_closed']=lambda port:port==8901
        env['receive_restart_after_settlement']()
        self.assertEqual(trace,['verified',('stop',units[1]),('restart',units[0]),'verified'])
        trace.clear()
        env['_base_browser_sidecar_enabled']=lambda:False
        active={8902:True}
        def run(argv,timeout):
            trace.append(tuple(argv[2:]))
            if argv[2:]==['stop',units[0]]:active[8902]=False
        env['run']=run
        env['_base_browser_local_closed']=lambda port:not active.get(port,False)
        with patch('pathlib.Path.exists',return_value=True):
            env['receive_restart_after_settlement']()
        self.assertEqual(trace,['verified',('stop',units[0]),('restart',*units),'verified'])
        self.assertEqual(env['receive_start'](),'original first commissioning')

    def test_hook_uses_existing_credentials_both_branches(self):
        original=['\n']*334
        original[153]='class Smoke:\n'
        original[154]='    def run(self, token, graph_password):\n'
        original[164]='        self.audit.append(("private", token))\n'
        original[165]='        self.audit.append(("legacy", graph_password))\n'
        original[308]='def check_live(policy, release, uid):\n'
        original[309]='    ss = []\n'
        original[310]='    pids = []\n'
        original[315]="    for i,role in enumerate(('mcp','graph')):\n"
        original[316]='        pids.append(730+i)\n'
        original[329]="    need(pids[0]!=pids[1], 'fixture legacy PID error')\n"
        original[330]='    return tuple(pids)\n'
        original[331]='if __name__ == "__main__":\n'
        original[332]='    pass\n'
        original=''.join(original).encode()
        bad=original.replace(b", 'fixture legacy PID error'",b"")
        with self.assertRaisesRegex(ValueError,'legacy owner listener proof'):
            _transform_hook(bad,sha256(bad).hexdigest())
        result=_append_before_main(_transform_hook(original,sha256(original).hexdigest()),
                                   Path('exact_hook_adapter.py').read_bytes())
        env={'__name__':'test_read_only'}
        exec(result,env)
        smoke=env['Smoke']()
        smoke.audit=[]
        env['_base_browser_sidecar_enabled']=lambda release=None:False
        smoke.run('fictional private','fictional owner')
        self.assertEqual(smoke.audit,[('private','fictional private'),('legacy','fictional owner')])
        smoke.audit=[]
        env['_base_browser_sidecar_enabled']=lambda release=None:True
        env['_base_browser_sidecar_smoke']=lambda old, password:old.audit.append(('native',password))
        smoke.run('fictional private','fictional owner')
        self.assertEqual(smoke.audit,[('private','fictional private'),('native','fictional owner')])
