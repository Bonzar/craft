"""Authenticated QA-only live smoke. Prints metadata, never secrets."""
import json
from pathlib import Path
import sys

import httpx

p = Path(sys.argv[1])
with httpx.Client(base_url='http://localhost:8893', trust_env=False, timeout=3) as m:
    h = {'accept':'application/json, text/event-stream','mcp-protocol-version':'2025-11-25'}
    req = {'jsonrpc':'2.0','id':1,'method':'tools/list','params':{}}
    assert m.post('/memory/mcp',headers=h,json=req).status_code == 401
    h['authorization'] = 'Bearer ' + (p/'mcp-token').read_text().strip()
    listed = m.post('/memory/mcp',headers=h,json=req)
    listed.raise_for_status()
    assert {'memory_history', 'memory_status', 'memory_search'} <= {tool['name'] for tool in listed.json()['result']['tools']}
    req.update(method='tools/call',params={'name':'memory_history','arguments':{'view_id':'thought-vm-synthetic-one'}})
    r = m.post('/memory/mcp',headers=h,json=req)
    r.raise_for_status()
    data=r.json()['result']
    assert not data.get('isError')
    assert 'ёж' in str(data.get('structuredContent') or json.loads(data['content'][0]['text']))
print('Authenticated synthetic MCP passed; no real data or model calls.')
