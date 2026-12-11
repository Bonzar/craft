"""Settings boundary for equivalent managed TEST/PROD native policy."""
from dataclasses import asdict
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from .portable_runtime import Settings, managed_service_connections
from .queue_parallelism import DEFAULTS


class ManagedPortableServicePolicy(TestCase):
    def setup_file(self, folder, lane):
        state=Path(folder).resolve()
        path=state/'settings.json'
        config=dict(stage=lane,state_directory=str(state),public_origin=f'https://{lane}.example.test',
                    browser_port=7443,private_port=7444,browser_service_host=f'base-{lane}',
                    hosted_sites={'read_token':'a'*64,'effects_token':'b'*64})
        connection={'capture_app_server_socket':'/run/craft-base-model/app-server.sock',
                    'capture_app_server_workdir':f'/var/lib/craft-codex-base-{lane}-empty'}
        env=dict(ASSERTION_RUNTIME_CONFIG=str(path),ASSERTION_RUNTIME_RELEASE='assertion-memory-v9.99.99',
                 ASSERTION_RUNTIME_GENERATION='f'*64)
        def load(service, **top):
            path.write_text(json.dumps(dict(config,service=service)|top))
            path.chmod(0o600)
            return Settings.load(env)
        return load,connection

    def test_existing_and_released_clean_json_are_exactly_equal_in_both_lanes(self):
        vectors=[]
        for lane in ('test','prod'):
            with TemporaryDirectory() as folder, self.subTest(lane=lane):
                load,connection=self.setup_file(folder,lane)
                current=dict(connection,provider='codex',capture_app_server_roles=True,
                             model='gpt-6.2-sol',reasoning_effort='low',timeout=None)
                old=load(current)
                self.assertEqual(managed_service_connections(current),connection)
                self.assertEqual(old,load(connection))
                self.assertEqual(old.browser_service_host,f'base-{lane}')
                self.assertEqual(old.sites_tokens,('a'*64,'b'*64))
                self.assertNotIn('a'*64,repr(old))
                self.assertEqual((old.service.provider,old.service.capture_app_server_roles,
                    old.service.model,old.service.reasoning_effort,old.service.timeout),
                    ('codex',True,'gpt-6.2-sol','low',None))
                self.assertEqual(old.service.source_workers,DEFAULTS['utterances'])
                v=asdict(old.service)
                for key in ('db','_deployment_stage','capture_app_server_workdir'):
                    del v[key]
                vectors.append(v)
        self.assertEqual(*vectors)

    def test_managed_legacy_toggles_cannot_limit_or_disable_processing(self):
        for lane in ('test','prod'):
            with TemporaryDirectory() as folder, self.subTest(lane=lane):
                load,connection=self.setup_file(folder,lane)
                stale=dict(connection,provider='none',capture_app_server_roles=False,
                           capture_app_server_session='old-probe',auto_process_fresh_mac=True,
                           source_event_ids=['stale-event'],queue_sessions_revision='f'*32,
                           processing_session_ids=[],source_workers=1)
                self.assertEqual(load(stale),load(connection))
                for override in ({'model':'other-model'},{'reasoning_effort':'high'},
                                 {'codex_job_timeout':60},{'timeout':120},
                                 {'capture_app_server_socket':None},{'command':['other-provider']}):
                    with self.assertRaises(ValueError):
                        load(connection|override)

    def test_unmanaged_portable_settings_keep_legacy_semantics(self):
        with TemporaryDirectory() as folder:
            load,_=self.setup_file(folder,'test')
            state=Path(folder).resolve()
            path=state/'settings.json'
            path.write_text(json.dumps(dict(stage='test',state_directory=str(state),
                public_origin='https://test.example.test',browser_port=7443,private_port=7444,
                service=dict(provider='none',processing_session_ids=[]))))
            cfg=Settings.load(dict(ASSERTION_RUNTIME_CONFIG=str(path),
                ASSERTION_RUNTIME_RELEASE='assertion-memory-v9.99.99',ASSERTION_RUNTIME_GENERATION='f'*64))
            self.assertEqual((cfg.service.provider,cfg.service.capture_app_server_roles,cfg.service.processing_session_ids),
                             ('none',False,()))
