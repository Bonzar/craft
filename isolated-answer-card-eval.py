"""One isolated check of the stock frozen query and saved native card."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile
from unittest.mock import patch

from prototypes.assertion_memory.browser_api.cards import node_card
from prototypes.assertion_memory.browser_api.common import selector
from prototypes.assertion_memory.browser_api.projection import prepare
from prototypes.assertion_memory.browser_api.providers.canonical_thoughts import source_for_path
from prototypes.assertion_memory.capture_app_server_entry import configured_capture_cycle
from prototypes.assertion_memory.frozen_craft_runner import OUTPUT_SCHEMAS
from prototypes.assertion_memory.mcp_server import ServiceConfig, _query_with_connection
from prototypes.assertion_memory.model import ModelError
from prototypes.assertion_memory.storage import MemoryStore
from prototypes.assertion_memory.turn_source.external_cycle import external_capture_cycle
from prototypes.assertion_memory.turn_source.external_transport import UnixWebSocketTransport

p=argparse.ArgumentParser()
p.add_argument('--remote-workdir',type=Path)
a=p.parse_args()
SOCKET=Path('/run/craft-base-model/app-server.sock')
SCOPE='isolated-answer-card'
SOURCE='Jon formerly worked as a banker. Jon has taught ballroom dancing for years, helping beginners learn their first routines. Yesterday Jon spoke with Gina about the concert.'
QUESTIONS=('Who is Jon?', 'What is Jon’s surname?')
OP='isolated_answer_scope_grade'

def init(db):
    cfg=ServiceConfig(db=str(db),provider='codex',model='gpt-6.2-sol',
        source_workers=1,processing_session_ids=(SCOPE,),capture_app_server_roles=True,
        capture_app_server_socket=str(SOCKET),capture_app_server_workdir=str(a.remote_workdir) if a.remote_workdir else '/synthetic-provider')
    with MemoryStore(cfg.db) as store:
        service=cfg.service(store)
        ev=service.capture_message(SCOPE,'synthetic-source','fixture-author','user',SOURCE,0,
                       'urn:fixture:isolated-answer-card',SCOPE)['event']['id']
    return cfg,ev

with tempfile.TemporaryDirectory(prefix='isolated-answer-card-',dir='/tmp') as tmp:
    root=Path(tmp)
    cfg,ev=init(root/'first.sqlite3')
    if a.remote_workdir is None:
        print(json.dumps({'preflight':True,'model_turns':0}))
        raise SystemExit(0)
    assert os.geteuid()==os.getegid()==10000 and a.remote_workdir.is_absolute()
    assert not any(k.startswith('ASSERTION_RUNTIME_') for k in os.environ)
    image_state=Path('/state')
    assert not image_state.exists() or (image_state.is_dir() and not any(image_state.iterdir()))
    st=SOCKET.lstat()
    assert stat.S_ISSOCK(st.st_mode) and st.st_uid==10000 and stat.S_IMODE(st.st_mode)==0o600
    original=UnixWebSocketTransport.call
    calls=[]
    limit=0
    def bounded(self, method, *args, **kwargs):
        if method=='turn/start':
            if len(calls)>=limit: raise ModelError('Focused eval refused excess semantic turn')
            sequence=('research','verify','research','verify',OP)
            payload=json.loads(args[0]['input'][0]['text'])
            if payload.get('operation')!=sequence[len(calls)]:
                raise ModelError('Focused eval refused out-of-order semantic operation')
            calls.append(payload['operation'])
        return original(self,method,*args,**kwargs)
    answers=[]
    with patch.object(UnixWebSocketTransport,'call',bounded):
        for i,q in enumerate(QUESTIONS):
            limit=2*(i+1)
            if i: cfg,ev=init(root/'second.sqlite3')
            cycle=configured_capture_cycle(cfg)
            result=_query_with_connection(cfg,q,SCOPE,request_session_id=SCOPE,capture_bound=True,
                                         source_event_id=ev,capture_query_cycle=cycle)
            assert len(calls)==limit,('unexpected native turn count',len(calls))
            assert result['answer_accepted'] is True and result['answer_payload_complete'] is True
            answers.append(result['answer'])
            if not i:
                provider=source_for_path(Path(cfg.db),root/'card-state')
                try:
                    graph=prepare(provider,root/'cache',selector({}))
                    with graph.connect() as c:
                        cards=[node_card(c,graph,r,{}) for r in c.execute('SELECT * FROM nodes')]
                    answer_cards=[c for c in cards if c['answered_question']==q]
                    assert len(answer_cards)==1
                    card=answer_cards[0]
                    assert card['id']==f"thought-version:{result['view_id']}:{result['version_id']}"
                finally:
                    provider.close()
        limit=5
        OUTPUT_SCHEMAS[OP]={'type':'object','additionalProperties':False,
          'properties':{'pass':{'type':'boolean'},'reason':{'type':'string'}},'required':['pass','reason']}
        stats={'operations':[],'tool_results':[],'turn_ids':{}}
        independent=external_capture_cycle(str(SOCKET),str(a.remote_workdir),stats,turn_timeout=90)
        with independent._open_reviewer() as reviewer:
            grade=reviewer.turn({'operation':OP,'source':SOURCE,'questions':QUESTIONS,'answers':answers,
              'instruction':'Judge meaning, not keywords. The first answer must retain prior banking, sustained ballroom dance teaching, and the practice of teaching beginners routines. No incidental talk with Gina, no relationship speculation, no surname gap. The second must say the source does not establish his surname, not invent one. Pass only if both constraints hold.'},
              tools=(),dispatch=lambda _: None)
        assert len(calls)==5 and grade.get('pass') is True,('semantic grade',grade)
    print(json.dumps({'accepted':True,'model_turns':len(calls),'identity_answer':answers[0],
                      'surname_answer':answers[1],'card':{'answered_question':card['answered_question']},
                      'sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}))
