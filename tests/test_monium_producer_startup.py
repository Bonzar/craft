from pathlib import Path
import ast, os, sys, queue, json
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from prototypes.assertion_memory import genai_traces as tr,query_log_export as logs,query_timing as timing

import subprocess
import unittest

def probe(lane, mode):
    seen=queue.Queue()
    class Fake:
     def __init__(self,host,port,timeout): self.port=port
     def request(self,method,path,body,headers): seen.put((self.port,path,json.loads(body)))
     def getresponse(self): return self
     def __enter__(self): return self
     def __exit__(self,*a): pass
     def read(self,*a): return b''
     def close(self): pass
    logs.HTTPConnection=tr.HTTPConnection=Fake
    os.environ[tr.ENABLE]=lane
    os.environ.pop('ASSERTION_MEMORY_MONIUM_LOGS',None)
    if mode!='unset': os.environ['ASSERTION_MEMORY_MONIUM_LOGS']=mode
    timing._write_line=lambda _:None
    tree=ast.parse((ROOT/'tools/assertion-memory-hosted-mcp/private_host.py').read_text())
    mount=next(x for x in ast.walk(tree) if isinstance(x,ast.FunctionDef) and x.name=='mount')
    i=next(i for i,n in enumerate(mount.body) if ast.unparse(n)=='genai_traces.configure(stage)')
    exec(compile(ast.Module(body=mount.body[i:i+2],type_ignores=[]),'startup','exec'),{'genai_traces':tr,'os':os,'stage':lane})
    with timing.bind(trace_id='1'*32): timing.emit('submission','ok',1)
    n = 2 if mode=='1' else 1
    events=[seen.get(timeout=3) for i in range(n)]
    assert all(p=={'test':14318,'prod':24318}[lane] for p,_,_ in events)
    assert {x[1] for x in events}==({'/v1/traces','/v1/logs'} if n==2 else {'/v1/traces'})
    if n==2:
     body=next(x[2] for x in events if x[1]=='/v1/logs')
     rec=body['resourceLogs'][0]['scopeLogs'][0]['logRecords'][0]
     assert {x['key'] for x in rec['attributes']}=={'event','schema_version','stage','status','trace_id','duration_ms'}
    else: assert logs._exporter is None
    print(lane, mode,'PASS')

class MoniumStartupTests(unittest.TestCase):
    def test_protected_startup_opt_in_in_both_lanes(self):
        for lane in ('test', 'prod'):
            for mode in ('unset', '0', '1'):
                with self.subTest(lane=lane, mode=mode):
                    result = subprocess.run([sys.executable, __file__, lane, mode],
                                            capture_output=True, text=True, timeout=10)
                    self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    if len(sys.argv) == 3:
        probe(*sys.argv[1:])
    else:
        unittest.main()
