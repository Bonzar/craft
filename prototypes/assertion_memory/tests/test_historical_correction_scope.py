"""Legacy owner admission resolves original pins, never the current ancestry head."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from prototypes.assertion_memory.correction_entitlement import (
    parse_correction_entitlement, require_correction_scope, source_card_scope)
from prototypes.assertion_memory.queue_pause_proof import ProofRejected, ProvenOwner
from prototypes.assertion_memory.storage import MemoryStore
from prototypes.assertion_memory.thought_service import ThoughtService


class HistoricalCorrectionScope(unittest.TestCase):
    def test_legacy_mixed_provenance_matches_one_raw_scope_at_pinned_versions(self):
        with TemporaryDirectory() as tmp, MemoryStore(Path(tmp)/'fixture.sqlite') as mem:
            svc=ThoughtService(mem)
            scope,other='fixture:reservoir','fixture:outside'
            with mem.transaction(write=True) as db:
                for rid,where in [('root',scope),('local',scope),('foreign',other)]:
                    db.execute('INSERT INTO memory_raw_events VALUES (?,?,?,?,?,?,?,?,?)',
                        (rid,'session',rid,'Synthetic instrumentation record.','fixture','fixture',
                         where,'2026-12-13T00:00:00Z',json.dumps({'role':'user'})))
            def source(raw, suffix, **kwargs):
                return svc.thoughts.publish('Synthetic '+suffix,origin={'kind':'source_interpretation',
                    'event_id':raw},bases=[{'event_id':raw,'span':{'start':0,'end':9}}],**kwargs)
            local=source('local','local calibration')
            extra=svc.thoughts.publish('Synthetic anchored inference.',origin={'kind':'inference'},
                                      bases=[{'thought_id':local.id}])
            foreign=source('foreign','other calibration')
            alien=svc.thoughts.publish('Synthetic outside inference.',origin={'kind':'inference'},
                                      bases=[{'thought_id':foreign.id}])
            def mixed(parent):
                return svc.thoughts.publish('Synthetic summary.',origin={'kind':'source_interpretation',
                    'event_id':'root'},bases=[{'event_id':'root'},
                    {'thought_id':parent.id,'span':{'start':0,'end':9}}])
            good,bad=mixed(extra),mixed(alien)
            unanchored=svc.thoughts.publish('Fabricated basis.',origin={'kind':'inference'},metadata={'synthetic':True})
            fabricated=mixed(unanchored)
            # Their current heads now point to the opposite scope, but old links
            # must continue to bind precisely to historical checked hashes.
            source('foreign','later outside record',thought_id=local.id,expected_version=1)
            source('local','later local record',thought_id=foreign.id,expected_version=1)
            old=svc.source(good.id,section='references',snapshot_id=1)
            owner='a'*64
            entitlement=parse_correction_entitlement({'owner_correction_entitlement':
                dict(owner_sha256=owner,lane='test',canonical_scope=scope)},
                bound_lane='test',bound_owner=owner)
            proof=ProvenOwner(owner,'b'*32,1,16,'c'*32,'test')
            with mem.transaction(write=True) as db:
                resolve=lambda card: source_card_scope(svc.thoughts,db,thought_id=card.id,expected_version=1)
                self.assertEqual(resolve(good),scope)
                self.assertEqual(require_correction_scope(entitlement,proof=proof,bound_lane='test',
                    requested_scope=scope,target_scope=resolve(good)),scope)
                for denied in (bad,fabricated):
                    with self.assertRaises(ProofRejected):
                        resolve(denied)
                with self.assertRaises(ProofRejected):
                    require_correction_scope(entitlement,proof=proof,bound_lane='test',
                                             requested_scope=other,target_scope=resolve(good))
                self.assertEqual(svc.source(good.id,section='references',snapshot_id=1),old)
                # A pin is not merely a label: altered historical bytes fail admission.
                db.execute("SAVEPOINT tamper")
                db.execute("UPDATE memory_raw_events SET prompt='tampered record' WHERE id='local'")
                with self.assertRaises(ProofRejected):
                    resolve(good)
                db.execute("ROLLBACK TO tamper")
                db.execute("RELEASE tamper")

    def test_signed_legacy_mixed_source_automatically_rechecks_its_dependent(self):
        from contextlib import nullcontext
        from hashlib import sha256
        import asyncio
        import runpy
        import secrets

        from prototypes.assertion_memory.queue_owner_domain import owner_operations
        from prototypes.assertion_memory.queue_pause_proof import make_owner_verifier, reserve_once
        from prototypes.assertion_memory.queue_pause_rest import make_queue_pause_rest
        from prototypes.assertion_memory.thought_corrections import PATH, PREPARE_PATH, RECHECKS
        from prototypes.assertion_memory.thought_worker import ThoughtWorker
        from prototypes.assertion_memory.mcp_server import ServiceConfig, _eligible_processing_work, _processing_selector
        from .test_thought_engine import ACCEPT

        with TemporaryDirectory() as tmp, MemoryStore(Path(tmp)/'fixture.sqlite') as mem:
            scope,session='fixture:legacy-mixed','fixture-legacy-session'
            rows=[('origin','Recorded meter reading 91.'),('anchor','Calibration sheet recorded.'),
                  ('unit','The unit is litres.')]
            calls=[]
            question='What was the recorded meter reading?'
            def fixture_provider(request):
                calls.append(request.task)
                owner_basis=next(r for r in request.records if r.get('role')=='owner_correction')
                independent=next(r for r in request.records if r.get('verification')=='original_source')
                self.assertEqual(owner_basis['verification'],'owner_attestation')
                self.assertEqual(owner_basis['fragments'][0]['text'],'Recorded meter reading 19.')
                self.assertEqual(independent['fragments'][0]['text'],'The unit is litres.')
                if request.task=='Construct thought':
                    return json.dumps({'thought':{'text':'The reading was 19 litres.',
                        'question':question,'support_fragments':[0,1]},'needs_detail':None})
                self.assertEqual(request.task,'Verify thought')
                return json.dumps(ACCEPT)

            svc=ThoughtService(mem,fixture_provider)
            with mem.transaction(write=True) as db:
                for rid,text in rows:
                    db.execute('INSERT INTO memory_raw_events VALUES (?,?,?,?,?,?,?,?,?)',
                        (rid,session,rid,text,'fiction','codex://fixture-original',scope,
                         '2026-12-13T00:00:00Z',json.dumps({'role':'user'})))
            earlier=svc.thoughts.publish('Calibration sheet recorded.',origin={'kind':'source_interpretation',
                       'event_id':'anchor'},bases=[{'event_id':'anchor'}])
            card=svc.thoughts.publish('Recorded meter reading 91.',origin={'kind':'source_interpretation',
                     'event_id':'origin'},bases=[{'event_id':'origin'},{'thought_id':earlier.id}])
            svc.thoughts.publish('Calibration notes were updated later.',thought_id=earlier.id,expected_version=1,
                                 origin={'kind':'source_interpretation','event_id':'anchor'},
                                 bases=[{'event_id':'anchor'}])
            dependent=svc.thoughts.publish('The reading was 91 litres.',question=question,
                        origin={'kind':'inference'},metadata={'verification':'accepted','protocol':'unified-thought-v1'},
                        bases=[{'thought_id':card.id},{'event_id':'unit'}])
            old=svc.source(card.id,section='references',snapshot_id=1)
            raw=svc.source('origin',0,len(rows[0][1]))
            owner,bearer,read_fp=(secrets.token_hex(32) for _ in range(3))
            secret=secrets.token_bytes(32)
            entitlement=parse_correction_entitlement({'owner_correction_entitlement':
                dict(owner_sha256=owner,lane='test',canonical_scope=scope)},
                bound_lane='test',bound_owner=owner)
            config=ServiceConfig(db=str(mem.path),provider='codex',model='gpt-6.2-sol',processing_session_ids=(session,))
            wrong_config=ServiceConfig(db=str(mem.path),provider='codex',model='gpt-6.2-sol',processing_session_ids=('unrelated-session',))
            unknown_fresh=ServiceConfig(db=str(mem.path),provider='codex',model='gpt-6.2-sol',processing_session_ids=(),
                                        auto_process_fresh_mac=True)
            from prototypes.assertion_memory.correction_entitlement import source_card_provenance
            with mem.transaction() as db:
                ancestry=source_card_provenance(db,thought_id=card.id,expected_version=1)
                self.assertEqual(ancestry.sessions,{session})
                self.assertEqual(ancestry.session_bases,{'stored_session_id_fallback'})
            dispatch=owner_operations(database=Path(mem.path),release_lease=nullcontext,
                        identity=lambda:('fixture-release','fixture-generation'),correction_entitlement=entitlement,
                        correction_queue_selector=lambda db:_processing_selector(config,db))
            signer_module=Path(__file__).resolve().parents[3]/'tools/assertion-memory-visual/asset-origin.py'
            signer=runpy.run_path(str(signer_module))['pause_signer']
            def request(path, data, *, prepare=False):
                def change(*,stage,proof,**args):
                    if prepare:
                        return dispatch('graph_node_correction_prepare',{'thought_id':args['thought_id']},
                                        authorize=lambda db:proof)
                    def authorize(db):
                        reserve_once(db,stage=stage,expected_revision=args['expected_revision'],proof=proof,path=path)
                        return proof
                    return dispatch('graph_node_signed_correct',args,authorize=authorize)
                app=make_queue_pause_rest(stage='test',enabled=True,path=path,read_sha256=read_fp,
                    write_sha256=sha256(bearer.encode()).hexdigest(),actor_sha256=owner,prepare=lambda:None,
                    verify_owner=make_owner_verifier(secret,owner,path=path),change=change,port=8893)
                wire=json.dumps(data,separators=(',',':')).encode()
                proof=signer('test',owner,secret,route=path)(wire,data['expected_revision'])
                headers={'authorization':'Bearer '+bearer,'content-type':'application/json',
                         'host':'127.0.0.1:8893',**proof}
                output=[]
                async def receive(): return {'type':'http.request','body':wire}
                async def send(event): output.append(event)
                asyncio.run(app(dict(type='http',method='PUT',path=path,client=('127.0.0.1',10000),
                    server=('127.0.0.1',8893),headers=[(k.encode(),v.encode()) for k,v in headers.items()]),
                    receive,send))
                return output[0]['status'],json.loads(output[1]['body'])

            status,prepared=request(PREPARE_PATH,dict(stage='test',thought_id=card.id,
                                                      expected_revision='0'*32),prepare=True)
            self.assertEqual(status,200)
            self.assertEqual((prepared['scope'],prepared['thought_version']),(scope,1))
            status,_=request(PATH,dict(stage='test',thought_id=card.id,thought_version=1,scope=scope,
                expected_revision=prepared['revision'],expected_correction_revision=0,request_id='synthetic-legacy',
                changes={'text':'Recorded meter reading 19.'}))
            self.assertEqual(status,200)
            self.assertEqual(svc.work.get(dependent.id)['status'],'pending')
            # WorkerLauncher.start uses this exact read-only probe before it can
            # spawn a process. Do not spawn any external process in the fixture.
            self.assertTrue(_eligible_processing_work(config,include_batches=False))
            self.assertFalse(_eligible_processing_work(wrong_config,include_batches=False))
            self.assertFalse(_eligible_processing_work(unknown_fresh,include_batches=False))
            wrong_worker=ThoughtWorker(svc.queue,svc.engine,lane='maintenance',
                processing_session_ids=wrong_config.processing_session_ids,owner_correction_entitlement=entitlement)
            self.assertIsNone(wrong_worker.work.claim(thought_id=dependent.id))
            worker=ThoughtWorker(svc.queue,svc.engine,lane='maintenance',processing_session_ids=(session,),
                                 owner_correction_entitlement=entitlement)
            task=worker.work.claim(thought_id=dependent.id)
            self.assertIsNotNone(task)
            outcome=worker._consolidate(task)
            self.assertEqual(outcome['status'],'completed',outcome)
            new=svc.thoughts.get(dependent.id)
            self.assertEqual((new.id,new.version,new.text),(dependent.id,2,'The reading was 19 litres.'))
            self.assertEqual(new.bases[1]['event_id'],'unit')
            self.assertEqual(svc.ready_query(question)['answer'],new.text)
            self.assertEqual(calls,['Construct thought','Verify thought'])
            self.assertEqual(svc.source(card.id,section='references',snapshot_id=1),old)
            self.assertEqual(svc.source('origin',0,len(rows[0][1])),raw)
            self.assertEqual(svc.thoughts.get(card.id),card)
            self.assertEqual(svc.thoughts.get(dependent.id,1),dependent)
            with mem.transaction() as db:
                self.assertIsNone(db.execute(f'SELECT 1 FROM {RECHECKS} WHERE dependent_id=?',(dependent.id,)).fetchone())
