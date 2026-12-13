"""The stock worker derives the qualified route from trusted portable TEST stage."""
from contextlib import closing, contextmanager
from dataclasses import asdict
import json
from pathlib import Path
import sqlite3
from unittest import TestCase
from unittest.mock import patch

from . import capture_app_server_entry, thought_processing
from .mcp_server import ServiceConfig,run_worker
from . import native_bounded_main_repair_test as repair_fixture
from .tests.test_source_window import Cycle,body,draft
from .portable_runtime import Settings


class NativePortableWorker(TestCase):
    setUp=repair_fixture.BoundedMainRepair.setUp
    capture=repair_fixture.BoundedMainRepair.capture
    status=repair_fixture.BoundedMainRepair.status
    exercise=repair_fixture.BoundedMainRepair.exercise

    def portable(self,stage,**additional):
        config=Path(self.db).parent/'settings.json'
        # The portable state path determines the real fixture database.
        assert Path(self.db).name=='memory.sqlite3'
        config.write_text(json.dumps({
            'stage':stage,'state_directory':str(config.parent),
            'public_origin':'https://test.example.org','browser_port':7443,'private_port':7444,
            'service':{'provider':'codex','model':'gpt-6.2-sol','capture_app_server_roles':True,
                       'capture_app_server_socket':'/run/model/app-server.sock',
                       'capture_app_server_workdir':'/work','processing_session_ids':[],**additional},
        }))
        parsed=Settings.load({'ASSERTION_RUNTIME_CONFIG':str(config),
            'ASSERTION_RUNTIME_RELEASE':'assertion-memory-v1.2.3',
            'ASSERTION_RUNTIME_GENERATION':'0'*64})
        return ServiceConfig(**json.loads(json.dumps(asdict(parsed.service))))

    def move_fixture_to_portable_db(self):
        from .storage import MemoryStore
        self.db=str(Path(self.db).resolve().with_name('memory.sqlite3'))
        self.store=self.enterContext(MemoryStore(self.db))
        self.config=ServiceConfig(db=self.db,provider='none',processing_session_ids=[])
        self.service=self.config.service(self.store)
        self.stream=self.service.ingest_register('fixture-supplier',self.session)
        for row in self.messages:
            row['delivery'].update({k:self.stream[k] for k in ('stream_id','epoch')})

    def dispatch(self,cycle,stage='test'):
        config=self.portable(stage)

        def terminal_batch():
            # This predicate runs on the supervisor and native source lanes.
            # Each read owns its connection and sees only committed batch state.
            uri = Path(config.db).absolute().as_uri() + '?mode=ro'
            with closing(sqlite3.connect(uri, uri=True, isolation_level=None)) as db:
                row = db.execute('SELECT state FROM memory_capture_batches WHERE batch_id=?',
                                 (self.batch_id,)).fetchone()
                return row is not None and row[0] in ('completed', 'blocked')

        def ordinary_pool(cfg,lock,idle_handoff,*,limit):
            # Stop after the batch commits, before unrelated follow-up work.
            return thought_processing._run_pool(cfg,lock,idle_handoff,limit,
                                                terminal_batch,lambda:False)
        with patch.object(capture_app_server_entry,'configured_capture_cycle',return_value=cycle), \
             patch.object(thought_processing,'run_pool',ordinary_pool):
            run_worker(config)
        return self.status()[0] in ('completed','blocked')

    def test_normal_portable_worker_repairs_then_commits_both_rows(self):
        self.move_fixture_to_portable_db()
        self.exercise('success')

    def test_normal_portable_worker_does_not_bypass_checker_no(self):
        self.move_fixture_to_portable_db()
        self.exercise('partial_invalid')

    def test_stage_derived_and_service_json_cannot_override(self):
        self.move_fixture_to_portable_db()
        self.assertEqual(self.portable('test')._deployment_stage,'test')
        self.assertEqual(self.portable('prod')._deployment_stage,'prod')
        with self.assertRaisesRegex(ValueError,'only database'):
            self.portable('prod',_deployment_stage='test')

    def test_prod_selects_same_native_review_for_supported_scope(self):
        self.exercise_existing_route('prod',True)

    def test_test_multi_draft_does_not_drop_thoughts_or_enter_checked_scope(self):
        self.exercise_existing_route('test',True)

    def exercise_existing_route(self,stage,multi):
        self.move_fixture_to_portable_db()
        ids=[r['event']['id'] for r in self.capture([
            r|{'position':i+1,'scope':'own'} for i,r in enumerate(self.messages)])['receipts']]
        candidates=[draft('The kettle boils water.',0),draft('The oven cooks bread.',1)]
        if multi:
            candidates.insert(1,draft('The kettle heats water.',0))
        fixture=Cycle(body(*candidates))
        dispatched=[]
        prepared=[]
        @contextmanager
        def cycle(event_id):
            dispatched.append(event_id)
            yield fixture
        def legacy(worker,event,drafts):
            if worker._capture_assertion_plans is None:
                prepared.append((event.id,len(drafts)))
            return None
        # For mixed TEST both rows must be outside the limited qualification
        # envelope before first review; PROD never enters it for either row.
        if multi:
            candidates.append(draft('The oven warms bread.',1))
            fixture.original=body(*candidates)
        with patch.object(thought_processing.TracedThoughtWorker,'_prepare_source_assertions',legacy):
            self.assertTrue(self.dispatch(cycle,stage))
        self.assertEqual(tuple(self.status()),('completed',None))
        self.assertEqual(dispatched,[ids[0]])
        self.assertEqual(prepared,[(eid,2 if multi else 1) for eid in ids])
        self.assertEqual({t.origin['event_id'] for t in self.service.thoughts.list_thoughts()},set(ids))
