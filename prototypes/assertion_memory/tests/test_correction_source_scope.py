import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from prototypes.assertion_memory.correction_entitlement import (
    parse_correction_entitlement, require_correction_scope, source_card_scope)
from prototypes.assertion_memory.queue_pause_proof import ProofRejected, ProvenOwner
from prototypes.assertion_memory.storage import MemoryStore
from prototypes.assertion_memory.thought_service import ThoughtService


class CorrectionSourceScope(unittest.TestCase):
    def test_only_exact_single_scope_raw_anchors_are_eligible(self):
        with TemporaryDirectory() as directory, MemoryStore(Path(directory)/'fixture.sqlite') as mem:
            thoughts = ThoughtService(mem).thoughts
            scope, outside = 'source:'+uuid4().hex, 'source:'+uuid4().hex
            with mem.transaction(write=True) as db:
                for raw, source_scope in [('first',scope),('other',outside),('shared','own')]:
                    db.execute('INSERT INTO memory_raw_events VALUES (?,?,?,?,?,?,?,?,?)',
                               (raw,'s',raw,'A recorded sentence.','fiction','fixture',
                                source_scope,'2026-12-13T12:00:00Z',json.dumps({'role':'user'})))
            basis = lambda raw: {'event_id':raw,'span':{'start':0,'end':10}}
            publish = lambda declared, raw, citations: thoughts.publish('A recorded fact.',
                origin={'kind':'source_interpretation','event_id':raw,'scope':declared}, bases=citations)
            card = publish(scope, 'first', [basis('first')])
            mixed = publish(scope, 'first', [basis('first'),basis('other')])
            wrong = publish(scope, 'other', [basis('other')])
            generic = publish('own', 'shared', [basis('shared')])
            unknown = publish('unknown', 'first', [basis('first')])
            owner = 'a'*64
            proof = ProvenOwner(owner, 'b'*32, 1, 16, 'c'*32, 'test')
            policy = parse_correction_entitlement({'owner_correction_entitlement':
                dict(owner_sha256=owner,lane='test',canonical_scope=scope)},
                bound_lane='test',bound_owner=owner)
            with mem.transaction(write=True) as db:
                actual = source_card_scope(thoughts, db, thought_id=card.id,expected_version=1)
                self.assertEqual(actual, scope)
                for denied in (mixed,wrong,generic,unknown):
                    with self.subTest(card=denied.id), self.assertRaises(ProofRejected):
                        source_card_scope(thoughts,db,thought_id=denied.id,expected_version=1)
                with self.assertRaises(ProofRejected):
                    require_correction_scope(policy,proof=proof,bound_lane='test',
                                             requested_scope=outside,target_scope=actual)
                db.execute("UPDATE memory_raw_events SET prompt=? WHERE id='first'", ('Tampered source.',))
                with self.assertRaises(ProofRejected):
                    source_card_scope(thoughts,db,thought_id=card.id,expected_version=1)

    def test_signed_loopback_correction_uses_exact_source_scope(self):
        from contextlib import nullcontext
        from hashlib import sha256
        import asyncio
        import runpy
        import secrets

        from prototypes.assertion_memory.database_clear import revision
        from prototypes.assertion_memory.queue_owner_domain import owner_operations
        from prototypes.assertion_memory.queue_pause_proof import make_owner_verifier, reserve_once
        from prototypes.assertion_memory.queue_pause_rest import make_queue_pause_rest
        from prototypes.assertion_memory.queue_rest import exact_database
        from prototypes.assertion_memory.thought_corrections import PATH, PREPARE_PATH

        with TemporaryDirectory() as directory:
            file=Path(directory)/'fixture.sqlite'
            with MemoryStore(file) as mem:
                svc=ThoughtService(mem)
                scope='source:'+uuid4().hex
                with mem.transaction(write=True) as db:
                    db.execute('INSERT INTO memory_raw_events VALUES (?,?,?,?,?,?,?,?,?)',
                               ('first','s','t','The reading was 19.','fiction','fixture',
                                scope,'2026-12-13T12:00:00Z',json.dumps({'role':'user'})))
                    generation=revision(db)
                card=svc.thoughts.publish('Reading 91.',origin={'kind':'source_interpretation',
                    'event_id':'first','scope':scope},bases=[{'event_id':'first','span':{'start':0,'end':19}}])
                identity=lambda:('fixture-release','fixture-generation')
                expected='0'*32
                secret=secrets.token_bytes(32)
                owner, bearer, read=(secrets.token_hex(32) for _ in range(3))
                policy=parse_correction_entitlement({'owner_correction_entitlement':
                    dict(owner_sha256=owner,lane='test',canonical_scope=scope)},
                    bound_lane='test',bound_owner=owner)
                perform=owner_operations(database=file,release_lease=nullcontext,identity=identity,
                                         correction_entitlement=policy)
                def change(*,stage,proof,**args):
                    def authorize(db):
                        reserve_once(db,stage=stage,expected_revision=expected,proof=proof,path=PATH)
                        return proof
                    return perform("graph_node_signed_correct",args,authorize=authorize)
                config=dict(stage='test',path=PATH,read_sha256=read,
                    write_sha256=sha256(bearer.encode()).hexdigest(),actor_sha256=owner,
                    verify_owner=make_owner_verifier(secret,owner,path=PATH),
                    prepare=lambda:None,change=change,port=8893)
                self.assertIsNone(make_queue_pause_rest(**config))   # No opt-in.
                app=make_queue_pause_rest(**config,enabled=True)
                signer_module=Path(__file__).resolve().parents[3]/'tools/assertion-memory-visual/asset-origin.py'
                signer=runpy.run_path(str(signer_module))['pause_signer']('test',owner,secret,route=PATH)
                intent=dict(stage='test',scope=scope,thought_id=card.id,thought_version=1,
                    expected_revision=expected,expected_correction_revision=0,request_id='r1',
                    changes={'text':'Reading 19.'})
                prepare_app=make_queue_pause_rest(**{**config,'path':PREPARE_PATH,
                    'verify_owner':make_owner_verifier(secret,owner,path=PREPARE_PATH),
                    'change':lambda *,stage,proof,thought_id,expected_revision:perform(
                        'graph_node_correction_prepare',{'thought_id':thought_id},authorize=lambda db:proof)},
                    enabled=True)
                sign_prepare=runpy.run_path(str(signer_module))['pause_signer'](
                    'test',owner,secret,route=PREPARE_PATH)
                def signed(intent, picker=signer):
                    body=json.dumps(intent,separators=(',',':')).encode()
                    return body,picker(body,intent['expected_revision'])
                def request(packet, *, prepare=False):
                    body,proof=packet
                    messages=[]
                    async def receive(): return {'type':'http.request','body':body}
                    async def send(event): messages.append(event)
                    headers={'authorization':'Bearer '+bearer,'content-type':'application/json',
                             'host':'127.0.0.1:8893',**proof}
                    asyncio.run((prepare_app if prepare else app)(dict(type='http',method='PUT',path=PREPARE_PATH if prepare else PATH,client=('127.0.0.1',10000),
                        server=('127.0.0.1',8893),headers=[(k.encode(),v.encode()) for k,v in headers.items()]),
                        receive,send))
                    return messages[0]['status'],json.loads(messages[1]['body'])
                prepare_packet=signed(dict(stage='test',thought_id=card.id,expected_revision='0'*32),sign_prepare)
                status,selection=request(prepare_packet,prepare=True)
                self.assertEqual(status,200)
                self.assertEqual((selection['scope'],selection['thought_version'],selection['correction_revision']),
                                 (scope,1,0))
                self.assertEqual(request(signed(dict(stage='test',thought_id='invalid',
                    expected_revision='0'*32),sign_prepare),prepare=True)[0],403)
                expected=selection['revision']
                intent['expected_revision']=expected
                self.assertEqual(request(signed({**intent,'scope':'outside'}))[0],403)

                from starlette.applications import Starlette
                from starlette.responses import JSONResponse
                from starlette.testclient import TestClient
                from prototypes.assertion_memory.browser_api.auth import COOKIE, OwnerStore
                from prototypes.assertion_memory.browser_api.browser_owner_api import BrowserOwnerAPI, PREFIX
                from prototypes.assertion_memory.browser_api.common import APIError
                from prototypes.assertion_memory.browser_api.correction_owner_api import CONTROL, CorrectionOwnerBridge
                from prototypes.assertion_memory.processing_control import Conflict

                def transport(command, *, preparing=False):
                    status,value=request(signed(command,sign_prepare if preparing else signer),prepare=preparing)
                    if status==409:
                        raise Conflict()
                    if status!=200:
                        raise APIError('correction_denied','Correction not granted',status)
                    return value

                browser_options=dict(stage='test',perform=lambda *_:None,queue_snapshot=lambda **_:None)
                self.assertFalse(any(CONTROL in route.path for route in BrowserOwnerAPI(**browser_options).routes()))
                bridge=CorrectionOwnerBridge('test',policy,
                    lambda cmd:transport(cmd,preparing=True),transport)
                api=BrowserOwnerAPI(**browser_options,correction_bridge=bridge)
                browser=Starlette(routes=api.routes(),exception_handlers={
                    APIError:lambda request,error:JSONResponse({'error':error.code},status_code=error.status)})
                browser.state.public_origin='http://testserver'
                password=secrets.token_hex(16)
                browser.state.owner=OwnerStore(Path(directory)/'visual',password=password)
                token,csrf=browser.state.owner.login(password,'testclient')
                client=TestClient(browser)
                client.cookies.set(COOKIE,token)
                headers={'origin':'http://testserver','x-csrf-token':csrf}
                url=PREFIX+CONTROL
                self.assertEqual(client.post(url+'/prepare',json={'thought_id':card.id},
                                             headers={'origin':'http://testserver'}).status_code,403)
                prepare_browser=lambda:client.post(url+'/prepare',headers=headers,json={'thought_id':card.id})
                first,second=prepare_browser(),prepare_browser()
                self.assertEqual((first.status_code,second.status_code),(200,200))
                change=dict(request_id='r1',changes={'text':'Reading 19.'})
                invalid=client.put(url,headers=headers,json={**first.json(),**change,'scope':'outside'})
                self.assertEqual(invalid.status_code,403)
                self.assertEqual(client.put(url,headers=headers,json={**first.json(),**change}).status_code,200)
                self.assertEqual(client.put(url,headers=headers,json={**first.json(),**change}).status_code,403)
                stale=client.put(url,headers=headers,json={**second.json(),**change,'request_id':'r2'})
                self.assertEqual(stale.status_code,409)
                self.assertEqual(stale.json()['error'],'correction_changed')
                self.assertIn('Откройте',stale.json()['message'])
                self.assertEqual(svc.thoughts.get(card.id),card)
                current=json.loads(svc.source(card.id)['content'])
                self.assertEqual((current['version'],current['text']),(1,'Reading 19.'))
                self.assertEqual(current['metadata']['owner_correction']['field_evidence']['text']['kind'],
                                 'signed_owner_correction')
                with mem.transaction() as db:
                    self.assertEqual(db.execute('SELECT count(*) FROM memory_thought_corrections').fetchone()[0],1)
