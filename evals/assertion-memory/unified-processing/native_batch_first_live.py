"""Run native batch intake and first-thought publication with real roles using a disposable DB."""
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import os
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from prototypes.assertion_memory.capture_batch import authorized_machine_batch, capture, run_next
from prototypes.assertion_memory.frozen_craft_runner import OUTPUT_SCHEMAS, serve_cycle
from prototypes.assertion_memory.storage import MemoryStore
from prototypes.assertion_memory.mcp_server import ServiceConfig


def require(condition, reason):
    if not condition:
        raise AssertionError(reason)


def main():
    source_text = 'Я измерил стенд «Марс»: его высота 18 см.'
    reply_text = 'Ты измерял вместе с ножками?'
    session = 'native-first-assertion-synthetic'
    with TemporaryDirectory(prefix='craft-native-first-assertion-') as tmp:
        work = Path(tmp)
        config = ServiceConfig(db=str(work/'fictional.sqlite3'), provider='codex',
                              model='gpt-6.2-sol', capture_app_server_roles=True,
                              source_workers=1, processing_session_ids=[])
        batch_id = 'e'*64
        with MemoryStore(config.db) as store:
            svc = config.service(store)
            stream = svc.ingest_register('fictional-native-first-eval', session)
            delivery = {k:stream[k] for k in ('stream_id','epoch')}
            messages = [dict(session_id=session, scope=session, actor_id='fixture-'+role, role=role,
                             message_id='fixture-'+role, source='urn:craft:fixture:native-first:'+role,
                             text=text, delivery=dict(delivery, seq=i))
                        for i,(role,text) in enumerate((('user',source_text),('assistant',reply_text)),1)]
            with authorized_machine_batch():
                registered = capture(svc,batch_id,messages)
            event_ids = [r['event']['id'] for r in registered['receipts']]
            require(len(set(event_ids))==2, 'The native batch failed to preserve individual receipts')
            require(run_next(config,store,lambda:False), 'The native worker did not claim the batch')
            with store.transaction() as con:
                status = con.execute('SELECT state,error_code FROM memory_capture_batches WHERE batch_id=?',
                                     (batch_id,)).fetchone()
            require(tuple(status)==('completed',None), 'Native batch did not publish: '+str(tuple(status)))
            require(all(svc.queue.get(eid).status=='completed' for eid in event_ids), 'A receipt was not completed')
            thoughts = svc.thoughts.list_thoughts()
            require(thoughts and all(t.version==1 for t in thoughts), 'Expected only first versions')
            require(any(t.origin.get('event_id')==event_ids[0] and any(
                b.get('event_id')==event_ids[0] and b.get('span') and b.get('meaning') for b in t.bases
            ) for t in thoughts), 'Missing exact user evidence on the new thought')
            observed = [t.text for t in thoughts]
        name='native_first_assertion_semantic_grade'
        OUTPUT_SCHEMAS[name]={'type':'object','additionalProperties':False,'properties':{
            'pass':{'type':'boolean'},'reason':{'type':'string'}}, 'required':['pass','reason']}
        binary,home,catalog = [Path(os.environ[k]).resolve(strict=True) for k in (
            'ASSERTION_CAPTURE_APP_SERVER_BIN','CODEX_HOME','ASSERTION_CAPTURE_APP_SERVER_CATALOG')]
        judge = work/'judge'
        judge.mkdir()
        with serve_cycle(binary,home,judge,{'operations':[],'tool_results':[],'turn_ids':{}},
                         stock_catalog=catalog)._open_reviewer() as reviewer:
            grade=reviewer.turn({'operation':name,'sources':[source_text,reply_text],
                'instruction':'Pass only if the measured height of the Mars stand is 18 cm and no '
                              'claim is made about whether the feet were included. The assistant message '
                              'is only a question, not another established fact.',
                'published':observed},tools=(),dispatch=lambda _:None)
        print(json.dumps({'stage':'native-first-assertion','receipt_count':len(event_ids),
                          'batch_state':status[0],'published':observed,'grade':grade},ensure_ascii=False),flush=True)
        require(grade['pass'] is True, 'Independent grader rejected the persisted meaning')


if __name__ == '__main__':
    main()
