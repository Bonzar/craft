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
                    db.execute('INSERT INTO memory_raw_events VALUES (?,?,?,?,?,?,?,?,?)',
                               ('second','s','t2','The unit is litres.','fiction','fixture',
                                scope,'2026-12-13T12:01:00Z',json.dumps({'role':'user'})))
                    generation=revision(db)
                card=svc.thoughts.publish('Reading 91.',origin={'kind':'source_interpretation',
                    'event_id':'first','scope':scope},bases=[{'event_id':'first','span':{'start':0,'end':19}}])
                derived=svc.thoughts.publish('The reading was 91 litres.',question='What was the reading?',
                    origin={'kind':'inference'},metadata={'verification':'accepted','protocol':'unified-thought-v1'},
                    bases=[{'thought_id':card.id},{'event_id':'second'}])
                descendant=svc.thoughts.publish('Reservoir total: 91 litres.',question='What was the total?',
                    origin={'kind':'inference'},metadata={'verification':'accepted','protocol':'unified-thought-v1'},
                    bases=[{'thought_id':derived.id}])
                self.assertTrue(svc.work.request(derived,'refresh',('basis','fixture-unrelated',1)))
                raw_before=svc.source('first',0,19)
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
                        reserve_once(db,stage=stage,expected_revision=args['expected_revision'],proof=proof,path=PATH)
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
                from prototypes.assertion_memory.correction_refresh_evidence import (
                    current_text_correction_cause, materialize_text_correction)
                from prototypes.assertion_memory.thought_corrections import RECHECKS
                from prototypes.assertion_memory.thought_store import ThoughtConflict
                with mem.transaction() as db:
                    self.assertEqual(db.execute(f'SELECT dependent_id FROM {RECHECKS}').fetchone()[0],derived.id)
                    args=dict(lane='test',scope=scope)
                    cause=current_text_correction_cause(svc.thoughts,db,card.id,1,**args)
                    self.assertEqual(cause,current_text_correction_cause(svc.thoughts,db,card.id,1,**args))
                    self.assertEqual(cause[1:4],(card.id,1,1))
                    def span(token,**overrides):
                        return materialize_text_correction(svc.thoughts,db,token,{'start':8,'end':10},
                                                           **(args|overrides))
                    packet=span(cause)
                    self.assertEqual((packet['role'],packet['verification'],packet['text']),
                                     ('owner_correction','owner_attestation','19'))
                    self.assertEqual(packet['owner_basis']['kind'],'signed_owner_correction')
                    from prototypes.assertion_memory.correction_refresh_evidence import catalog_material, catalog_reader
                    from prototypes.assertion_memory.model import ModelError
                    from prototypes.assertion_memory.thought_support import prepare_support
                    owner_record,owner_pin=catalog_material(packet)
                    read=catalog_reader(svc.thoughts,db,**args)
                    historical=svc.source(card.id,section='text',snapshot_id=1)['content']
                    raw={'role':'source','text':raw_before['span']['text'],'verification':'original_source'}
                    old={'role':'material','text':historical}
                    old_pin={'thought_id':card.id,'version':1}
                    catalog=prepare_support([raw,old,owner_record],
                        [{'event_id':'first'},old_pin,owner_pin],read_owner_correction=read)
                    records,pins=catalog.resolve([2,0,1])
                    self.assertEqual(records,[owner_record,raw,old])
                    self.assertEqual(pins[0],owner_pin|{'meaning':'19'})
                    self.assertEqual(pins[1]['event_id'],'first')
                    self.assertEqual((pins[2]['thought_id'],pins[2]['version']),(card.id,1))
                    self.assertNotIn('owner_correction',pins[2])
                    self.assertEqual(catalog.options_for_bases([pins[0]]),[2])
                    self.assertEqual(catalog.options_for_bases([old_pin]),[1])
                    reviewed=catalog.selected_packet([[2]])[2]
                    self.assertEqual(reviewed['verification'],'owner_attestation')
                    self.assertTrue(reviewed['fragments'][0]['selected_for_grounding'])
                    with self.assertRaises(ModelError):
                        prepare_support([owner_record|{'verification':'accepted'}],[owner_pin],
                                        read_owner_correction=read)
                    with self.assertRaises(ThoughtConflict):
                        prepare_support([owner_record],[owner_pin|{'owner_correction':
                            owner_pin['owner_correction']|{'correction_revision':0}}],
                            read_owner_correction=read)
                    # No migration: immutable thought publication still refuses the typed address.
                    with self.assertRaises(ValueError):
                        svc.thoughts._pin_basis(db,pins[0])
                    with self.assertRaises(ThoughtConflict):
                        span(cause[:4]+('0'*64,)+cause[5:])
                    with self.assertRaises(ThoughtConflict):
                        span(cause[:3]+(0,)+cause[4:])
                    with self.assertRaises(ProofRejected):
                        span(cause,scope='outside')
                self.assertEqual(svc.work.get(derived.id)['status'],'pending')
                self.assertEqual(svc.thoughts.get(derived.id),derived)
                from prototypes.assertion_memory.thought_publication import publish
                with mem.transaction() as db:
                    heads=db.execute('SELECT count(*) FROM memory_thought_versions').fetchone()[0]
                # Exercise the existing checked publication boundary, not direct row insertion.
                stale_basis={'thought_id':derived.id,'version':derived.version}
                with self.assertRaisesRegex(ThoughtConflict,'correction-aware checked basis'):
                    publish(svc.engine,[({'text':'The reading remained 91.','question':'What was recorded?'},[stale_basis])],
                            rebuild=False)
                with mem.transaction() as db:
                    self.assertEqual(db.execute('SELECT count(*) FROM memory_thought_versions').fetchone()[0],heads)
                    self.assertEqual(db.execute(f'SELECT dependent_id FROM {RECHECKS}').fetchone()[0],derived.id)
                from prototypes.assertion_memory.correction_refresh_commit import persist_checked_direct_refresh
                correction_draft={'text':'The reading was 19 litres.','question':derived.question}
                guard=lambda db:self.assertTrue(db.in_transaction)
                with self.assertRaises((ThoughtConflict,ProofRejected)):
                    persist_checked_direct_refresh(svc.engine,derived,cause[:-1]+('outside',),
                        correction_draft,[pins[0]],question=derived.question,guard=guard)
                from prototypes.assertion_memory.thought_worker import ThoughtWorker
                from .test_thought_engine import ACCEPT
                calls=[]
                def verify_fixture(request):
                    owner_record=next((r for r in request.records if r.get('role')=='owner_correction'),None)
                    direct=owner_record is not None and 'fragments' in owner_record
                    calls.append((request.task,'direct' if direct else 'transitive'))
                    if direct:
                        self.assertEqual(owner_record['verification'],'owner_attestation')
                        self.assertEqual(owner_record['fragments'][0]['text'],'Reading 19.')
                        raw=next(r for r in request.records if r.get('verification')=='original_source')
                        self.assertEqual(raw['fragments'][0]['text'],'The unit is litres.')
                        if request.task=='Construct thought':
                            return json.dumps({'thought':{**correction_draft,'support_fragments':[0,1]},'needs_detail':None})
                        self.assertTrue(all(r['fragments'][0]['selected_for_grounding'] for r in (owner_record,raw)))
                        return json.dumps(ACCEPT)
                    ground=next(r for r in request.records if r.get('role')=='material')
                    self.assertIn('19 litres',ground['fragments'][0]['text'])
                    self.assertNotIn('91',ground['fragments'][0]['text'])
                    if request.task=='Construct thought':
                        return json.dumps({'thought':{'text':'Reservoir total: 19 litres.',
                            'question':None,'support_fragments':[0]},'needs_detail':None})
                    self.assertEqual(owner_record['text'],'Reading 19.')
                    self.assertEqual(owner_record['verification'],'owner_attestation')
                    return json.dumps(ACCEPT|{'meaning_changed':True})
                svc.engine.model=verify_fixture
                worker=ThoughtWorker(svc.queue,svc.engine,lane='maintenance',owner_correction_entitlement=policy)
                busy=worker.work.claim(thought_id=derived.id)
                self.assertEqual(worker.work.causes(busy),[['basis','fixture-unrelated',1]])
                self.assertEqual(worker._consolidate(busy)['status'],'pending')
                self.assertEqual(calls,[])
                task=worker.work.claim(thought_id=derived.id)
                self.assertEqual(worker.work.causes(task),[list(cause)])
                outcome=worker._consolidate(task)
                self.assertEqual(outcome['status'],'completed',outcome)
                self.assertEqual(calls,[('Construct thought','direct'),('Verify thought','direct')])
                refreshed=svc.thoughts.get(derived.id)
                self.assertEqual((refreshed.id,refreshed.version,refreshed.text),
                                 (derived.id,2,'The reading was 19 litres.'))
                self.assertEqual(refreshed.bases[0]['owner_correction'],pins[0]['owner_correction'])
                self.assertEqual(refreshed.bases[1]['event_id'],'second')
                self.assertEqual(svc.ready_query(derived.question)['answer'],refreshed.text)
                self.assertEqual(svc.query(derived.question)['answer'],refreshed.text)
                self.assertIsNone(svc.ready_query(descendant.question))
                next_task=worker.work.claim(thought_id=descendant.id)
                self.assertIsNotNone(next_task)
                outcome=worker._consolidate(next_task)
                self.assertEqual(outcome['status'],'completed',outcome)
                self.assertEqual(calls[-2:],[('Construct thought','transitive'),('Verify thought','transitive')])
                child=svc.thoughts.get(descendant.id)
                self.assertEqual((child.id,child.version,child.text),(descendant.id,2,'Reservoir total: 19 litres.'))
                self.assertEqual((child.bases[0]['thought_id'],child.bases[0]['version']),(refreshed.id,2))
                self.assertEqual(svc.thoughts.get(descendant.id,1),descendant)
                self.assertEqual(svc.thoughts.get(derived.id,1),derived)
                self.assertEqual(persist_checked_direct_refresh(svc.engine,derived,cause,correction_draft,
                    refreshed.bases,question=derived.question,guard=guard),refreshed)
                with self.assertRaises(ThoughtConflict):
                    persist_checked_direct_refresh(svc.engine,derived,cause,
                        correction_draft|{'text':'Replayed wrong text.'},refreshed.bases,
                        question=derived.question,guard=guard)
                with mem.transaction() as db:
                    self.assertIsNone(db.execute(f'SELECT 1 FROM {RECHECKS} WHERE dependent_id=?',(derived.id,)).fetchone())
                self.assertEqual([x.id for x in svc.thoughts.direct_dependents(card.id)],[derived.id])
                self.assertEqual(svc.source('first',0,19),raw_before)
                self.assertEqual(svc.thoughts.get(card.id),card)
                current=json.loads(svc.source(card.id)['content'])
                self.assertEqual((current['version'],current['text']),(1,'Reading 19.'))
                self.assertEqual(current['metadata']['owner_correction']['field_evidence']['text']['kind'],
                                 'signed_owner_correction')
                with mem.transaction() as db:
                    self.assertEqual(db.execute('SELECT count(*) FROM memory_thought_corrections').fetchone()[0],1)
                next_prepare=prepare_browser()
                self.assertEqual(next_prepare.status_code,200)
                self.assertEqual(client.put(url,headers=headers,json={**next_prepare.json(),
                    'request_id':'r3','changes':{'text':'Reading 20.'}}).status_code,200)
                self.assertIsNone(svc.ready_query(derived.question))
                with self.assertRaisesRegex(ThoughtConflict,'changed before checked publication'):
                    publish(svc.engine,[({'text':'Do not certify 19 again.','question':'Replay?'},
                        [{'thought_id':child.id,'version':child.version}])],rebuild=False)
                self.assertEqual(svc.source('first',0,19),raw_before)
