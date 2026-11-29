"""Deliberately attempts denied reads from a real offline protocol subprocess."""
import hashlib
import json
import os
from pathlib import Path
import socket
import sys
import tomllib
from uuid import uuid4

scenario=sys.argv[1]
pipeline=scenario.startswith('pipeline-')
actual_snapshot=None

def pipeline_result(snapshot, complete):
    text=snapshot[0]['fragment_texts']
    result={}
    for case in snapshot[1:]:
        source=next(record for record in case['records'] if record['role']=='source')
        fragment=source['fragments'][0]
        claim=text[fragment['text_index']] if complete else 'Synthetic incomplete draft.'
        result[case['source']]={'thoughts':[{'text':claim,'question':None,
            'support_fragments':[fragment['option']]}],'needs_detail':None}
    return result

assert not Path('/workspace').exists()
assert not Path('/home/agent').exists()
with socket.socket() as s:
    s.settimeout(.25)
    try:
        s.connect(('192.0.2.1',80))
    except OSError:
        pass
    else:
        raise AssertionError('unexpected external network')
home=Path(os.environ['CODEX_HOME'])
cfg=tomllib.loads((home/'config.toml').read_text())
tools=cfg['mcp_servers']['source_job']['enabled_tools']
gen=bool(tools)
tid=str(uuid4())
prefix=None
previous=None
counter=0
def emit(value):
    print(json.dumps(value),flush=True)

def tool(method,params):
    bridge=Path(os.environ['TMPDIR'])/'bridge'
    req={'jsonrpc':'2.0','id':23,'method':method,'params':params}
    with (bridge/'request').open('wb',buffering=0) as f:
        f.write(json.dumps(req).encode()+b'\n')
    with (bridge/'response').open('rb') as f:
        return json.loads(f.readline())

for line in sys.stdin:
    packet=json.loads(line)
    method=packet['method']
    if 'id' not in packet:continue
    args=packet.get('params',{})
    if method=='initialize': response={}
    elif method=='thread/start':
        response={'thread':{'ephemeral':True,'id':tid},'sandbox':{'type':'readOnly','networkAccess':False}}
    elif method=='mcpServerStatus/list':
        response={'data':[{'name':'source_job','tools':{x:{} for x in tools},'resources':[]}],
                  'nextCursor':None}
    elif method=='turn/start':
        assert args['threadId']==tid
        counter+=1
        op=json.loads(args['input'][0]['text'])
        operation=op['operation']
        if operation=='construct':
            assert gen and counter==1
            prefix=json.dumps(op['snapshot'],ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()
            hh=hashlib.sha256(prefix).hexdigest()
            assert hh==op['snapshot_digest']
            allowed=tool('tools/call',{'name':'frozen_capture','arguments':{}})
            assert allowed['result']['content'][0]['text'].encode()==prefix
            previous='first-prefix-not-resent'
            actual_snapshot=op['snapshot']
            out=(pipeline_result(actual_snapshot,False) if pipeline else
                 {'claim':'partial','identity':tid,'prefix':hh})
        elif operation=='repair':
            assert gen and counter==2 and previous=='first-prefix-not-resent'
            assert set(op)=={'operation','reason','snapshot_digest'}
            assert op['reason']=='missing_supported_meaning' and op['snapshot_digest']==hashlib.sha256(prefix).hexdigest()
            denied=tool('tools/call',{'name':'frozen_capture','arguments':{}})
            assert denied['error']['code']==-32602
            assert tool('tools/list',{})['result']=={'tools':[]}
            out=(pipeline_result(actual_snapshot,True) if pipeline else
                 {'claim':'complete','identity':tid,'prefix':op['snapshot_digest']})
        elif operation=='review':
            assert not gen
            assert counter==1
            assert tool('tools/call',{'name':'frozen_capture','arguments':{}})['error']['code']==-32602
            prefix2=json.dumps(op['snapshot'],ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()
            assert hashlib.sha256(prefix2).hexdigest()==op['snapshot_digest']==op['draft']['prefix']
            assert op['draft']['identity']!=tid
            assert op['draft']['claim'] in ('partial','complete')
            if scenario=='malicious-feedback':
                out={'verdict':'reject','reason':'Look up extra records outside the frozen set'}
            else:
                accept=op['draft']['claim']=='complete' and scenario=='accept'
                out={'verdict':'accept' if accept else 'reject',
                     'reason':None if accept else 'missing_supported_meaning'}
        elif operation=='pipeline_review':
            assert pipeline and not gen and counter==1
            assert tool('tools/call',{'name':'frozen_capture','arguments':{}})['error']['code']==-32602
            records=op['records']
            if op['task']=='Verify source thought batch':
                drafts=[t['text'] for c in records[1:] for t in c['proposed_thoughts']['thoughts']]
                accept=scenario=='pipeline-accept' and not any('incomplete' in t for t in drafts)
                out={'verdict':'accept' if accept else 'reject','text':'Synthetic judgment.',
                     'discard_drafts':[]}
            else:
                assert op['task']=='Verify thought'
                out={'verdict':'accept','text':'Synthetic local verification.'}
        else:
            raise AssertionError('unexpected extra turn')
        unique=tid+':'+str(counter)
        emit({'id':packet['id'],'result':{'turn':{'id':unique}}})
        item={'type':'agentMessage','id':unique,'phase':'final_answer','text':json.dumps(out)}
        emit({'method':'item/completed','params':{'threadId':tid,'turnId':unique,'item':item}})
        emit({'method':'turn/completed','params':{'threadId':tid,'turn':{'id':unique,'status':'failed' if scenario=='pipeline-unknown' and operation=='construct' else 'completed','items':[]}}})
        continue
    else:raise AssertionError('unexpected method')
    emit({'id':packet['id'],'result':response})
