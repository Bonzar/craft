"""Generate a quiescent SQLite fixture with receipts, queues and a versioned graph."""
import os
from pathlib import Path
import sys

from prototypes.assertion_memory.capture_batch import authorized_machine_batch, capture
from prototypes.assertion_memory.mcp_server import ServiceConfig
from prototypes.assertion_memory.query_jobs import QueryJobs
from prototypes.assertion_memory.storage import MemoryStore
from prototypes.assertion_memory.thought_processing_selection import processing_cohort
from prototypes.assertion_memory.thought_worker_queue import ThoughtWorkQueue


def make_fixture(path):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    os.close(fd)
    with MemoryStore(str(path)) as store:
        service = ServiceConfig(db=str(path), provider='none', processing_session_ids=[]).service(store)
        session = 'synthetic-pg72-migration'
        scope = 'synthetic-pg72-owner'
        stream = service.ingest_register('synthetic-pg72-producer', session)
        texts = ('Ключ 🧩: ёж.', 'The fictional label is green.', 'The fictional label is blue.')
        messages = [dict(session_id=session, scope=scope, message_id=f'migration-{index}', actor_id='fixture',
                         role='user', text=text, source='fixture://pg72/migration', position=index*2,
                         delivery=dict(stream_id=stream['stream_id'], epoch=stream['epoch'], seq=index))
                    for index, text in enumerate(texts, 1)]
        with authorized_machine_batch():
            receipt = capture(service, 'a'*64, messages)
            repeat = capture(service, 'a'*64, messages)
            assert [entry['event'] for entry in receipt['receipts']] == [entry['event'] for entry in repeat['receipts']]
        events = [entry['event']['id'] for entry in receipt['receipts']]
        origin = dict(kind='source_interpretation', event_id=events[0], scope=scope, session_id=session)
        basis = dict(event_id=events[0], span=dict(start=8, end=10), meaning='ёж')
        first = service.thoughts.publish('В ключе записано «ёж».', origin=origin, bases=[basis],
                                         thought_id='thought-pg72-migration-root')
        dependent = service.thoughts.publish('Синтетическая ссылка на прежнюю версию.', origin=origin,
                                             bases=[dict(thought_id=first.id, version=first.version)],
                                             thought_id='thought-pg72-migration-dependent')
        second = service.thoughts.publish('В вымышленном ключе записано «ёж».', origin=origin, bases=[basis],
                                          thought_id=first.id, expected_version=first.version)
        service.thoughts.connect(dependent.id, second.id, 'Синтетическая связь',
                                 source_version=dependent.version, target_version=second.version)
        work = ThoughtWorkQueue(service.queue, (session,))
        with processing_cohort((session,)):
            assert work.request(dependent, 'refresh', ('synthetic-basis',first.id,second.version))
        questions = QueryJobs(str(path),None,None)
        questions._init()
        for key, query, result in (
                ('migration-ready','Что записано в ключе?',{'answer_accepted':True,'answer':'«ёж»'}),
                ('migration-pending','What is the fictional label?',None)):
            request = questions._wire(dict(query=query,scope=scope,request_session_id=session))
            assert questions._submission(request,key,result,insert=True,proposed_id=key) == key


if __name__ == '__main__':
    make_fixture(Path(sys.argv[1]).resolve())
