from pathlib import Path
from unittest import TestCase

from compose_pinned_host_pair import _transform_hook, _embedded
import json

def load(name, **globals_):
    env=dict(globals_)
    exec(compile(Path(name).read_bytes(),name,'exec'),env)
    return env

def need(assertion):
    if not assertion: raise ValueError('existing smoke rejected')


class Tests(TestCase):
    def test_actual_smoke_uses_old_credential_without_custom_auth_path(self):
        trace=[]
        env=load('exact_hook_adapter.py',need=need)
        helper=env['_base_browser_sidecar_smoke']
        class Smoke:
            def request(self, port, path, *, body=None, headers=None):
                trace.append((port,path,body,headers))
                if path.endswith('/graph'):return 401,b''
                return self.status,self.data
        s=Smoke()
        s.status,s.data=200,b'{"owner":true,"csrf_token":"fixture"}'
        helper(s,'fictional-only')
        self.assertEqual([p[:2] for p in trace],[(8902,'/api/v1/graph'),(8902,'/api/v1/session')])
        self.assertEqual(trace[0][3],{'Host':trace[1][3]['Host']})
        self.assertEqual(trace[1][3]['Origin'],'https://'+trace[1][3]['Host'])
        self.assertNotIn('Authorization',trace[1][3])
        self.assertEqual(json.loads(trace[1][2]),{'password':'fictional-only'})
        s.status=403
        with self.assertRaises(ValueError):helper(s,'fictional-only')
        s.status,s.data=200,b'{"owner":false}'
        with self.assertRaises(ValueError):helper(s,'fictional-only')

    def test_guard_does_not_revive_legacy_on_next_native_release(self):
        units=('assertion-production-deploy-mcp.service','assertion-production-deploy-graph.service')
        calls=[]
        env=load('exact_guard_adapter.py',NEW=units,userctl=lambda flag:['systemctl','--user'],
                 run=lambda argv,timeout:calls.append(tuple(argv[2:])))
        env['_base_browser_sidecar_enabled']=lambda:True
        env['_base_browser_local_closed']=lambda port:port==8901
        for _ in range(2):env['_base_browser_restart_selected']()
        self.assertEqual(calls,[('stop',units[1]),('restart',units[0])]*2)
        env['_base_browser_local_closed']=lambda port:False
        with self.assertRaises(ValueError):env['_base_browser_restart_selected']()
        self.assertEqual(calls[-1],('stop',units[1]))

    def test_only_same_mcp_pid_can_pass_native_graph_socket(self):
        socket_pid=864
        def check(ss, port, pid):
            if (port,pid)!=(8902,socket_pid):raise ValueError('socket mismatch')
        env=load('exact_hook_adapter.py',check_listener=check,StartupNotListening=ValueError)
        env['_base_browser_local_closed']=lambda port:port==8901
        env['_base_browser_sidecar_check_listener']('',864)
        with self.assertRaises(ValueError):env['_base_browser_sidecar_check_listener']('',865)
        env['_base_browser_local_closed']=lambda port:False
        with self.assertRaises(ValueError):env['_base_browser_sidecar_check_listener']('',864)
