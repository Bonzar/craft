import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from ..pg_isolated_runtime import IsolatedPGSettings, external_cycle_factory
from ..portable_runtime import Settings


class IsolatedLaunch(unittest.TestCase):
    def setUp(self):
        self.state = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.config = self.state/'base.json'
        self.config.touch(mode=0o600)
        self.profile = dict(stage='test',state_directory=str(self.state/'instance'),public_origin='https://visual.test',
                            browser_port=8891,private_port=8893,service={'provider':'none'},
                            storage=dict(version=2,backend='postgresql',postgres=dict(schema='pg72_data_test',
                                schema_version=1,adapter_version='base-pg-core-contract-v1',stage='test',migration_version=72)))
        self.profile['pg_isolated_scope'] = dict(session='synthetic',scope='synthetic-owner',
                                                 fingerprint='a'*64,mode='variable_held')
        self.environment = dict(ASSERTION_RUNTIME_CONFIG=str(self.config),
                                ASSERTION_RUNTIME_RELEASE='assertion-memory-v9.2.21',
                                ASSERTION_RUNTIME_GENERATION='1'*64)
        self.seal = self.enterContext(patch('prototypes.assertion_memory.pg_sealed_profile.verify_seal'))
        self.connect = self.enterContext(patch('prototypes.assertion_memory.pg_launch_readiness.mounted_connections'))
        self.check = self.enterContext(patch('prototypes.assertion_memory.pg_launch_readiness.check_candidate'))

    def load(self, **options):
        self.config.write_text(json.dumps(self.profile))
        return Settings.load(self.environment,**options)

    def test_opt_in_uses_same_seal_and_role_preflight_and_demands_unix_socket(self):
        admitted = self.load(isolated_postgres=True)
        self.assertIsInstance(admitted,IsolatedPGSettings)
        self.seal.assert_called_once_with(*admitted.identity)
        self.connect.assert_called_once_with('test',unix_only=True)
        self.check.assert_called_once()
        self.assertIs(admitted.connections,self.connect.return_value)

    def test_normal_launch_keeps_its_existing_refusal(self):
        with self.assertRaisesRegex(ValueError,'invalid Base runtime config'):
            self.load()
        del self.profile['pg_isolated_scope']
        with self.assertRaisesRegex(ValueError,'normal product admission incomplete'):
            self.load()

    def test_isolated_flag_never_accepts_sqlite_or_a_managed_browser_host(self):
        pg = self.profile['storage']
        self.profile['storage'] = {'version':1,'backend':'sqlite'}
        with self.assertRaisesRegex(ValueError,'explicit versioned PostgreSQL target required'):
            self.load(isolated_postgres=True)
        self.profile['storage'] = pg
        self.profile['browser_service_host'] = 'base-internal'
        with self.assertRaises(ValueError):
            self.load(isolated_postgres=True)

    def test_delivery_rejects_sqlite_before_resolving_any_connection(self):
        self.environment['ASSERTION_RUNTIME_EXPECT_STORAGE'] = 'postgresql'
        del self.profile['pg_isolated_scope']
        self.profile['storage'] = {'version':1,'backend':'sqlite'}
        with self.assertRaisesRegex(ValueError,'delivery requires signed TEST PostgreSQL storage'):
            self.load()
        self.seal.assert_not_called()
        self.connect.assert_not_called()

    def test_isolated_profile_uses_no_prod_or_wide_fingerprint_binding(self):
        self.profile['pg_isolated_scope']['fingerprint'] = 'a'
        with self.assertRaisesRegex(ValueError,'protected synthetic lane'):
            self.load(isolated_postgres=True)
        self.profile['pg_isolated_scope']['fingerprint'] = 'a'*64
        self.profile['stage'] = 'prod'
        self.profile['storage']['postgres']['stage'] = 'prod'
        with self.assertRaisesRegex(ValueError,'invalid Base storage configuration'):
            self.load(isolated_postgres=True)

    def test_external_model_cycle_enters_the_native_context(self):
        from contextlib import contextmanager
        seen = []
        @contextmanager
        def admitted():
            seen.append('entered')
            yield 'open cycle'
            seen.append('closed')
        stats = {}
        with patch('prototypes.assertion_memory.turn_source.external_cycle.external_capture_cycle',
                   return_value=admitted()) as open_cycle:
            factory = external_cycle_factory('/fixture/model.sock','/fixture',stats=stats,turn_timeout=20)
            with factory() as cycle:
                self.assertEqual(cycle,'open cycle')
            open_cycle.assert_called_once_with('/fixture/model.sock','/fixture',stats,turn_timeout=20)
        self.assertEqual(seen,['entered','closed'])

    def test_no_flag_requires_the_permit_before_resolving_the_signed_mount(self):
        self.profile['pg_launch_admission'] = True
        self.profile['storage']['postgres']['migration_version'] = 73
        self.profile['pg_isolated_scope']['background'] = True
        with patch('prototypes.assertion_memory.pg_launch_admission.verify_launch_admission',
                   return_value='a'*64) as permit:
            admitted = self.load()
            permit.assert_called_once_with(self.config,self.config.read_bytes(),admitted.identity)
        self.assertTrue(admitted.background)
        self.connect.assert_called_once_with('test',unix_only=True,expected_digest='a'*64)

    def test_stale_permit_fails_before_ordinary_connection_preflight(self):
        self.profile['pg_launch_admission'] = True
        self.profile['storage']['postgres']['migration_version'] = 73
        with patch('prototypes.assertion_memory.pg_launch_admission.verify_launch_admission',
                   side_effect=ValueError('PostgreSQL launch permit is not current')):
            with self.assertRaisesRegex(ValueError,'launch permit is not current'):
                self.load()
        self.connect.assert_not_called()

    def pg74_profile(self):
        self.profile['pg_launch_admission'] = True
        self.profile['storage']['postgres']['migration_version'] = 74

    def test_pg74_preflight_verifies_seal_permit_mount_and_roles_in_order(self):
        self.pg74_profile()
        calls = []
        mount_digest = 'b'*64

        def record(name, result):
            def called(*args, **kwargs):
                calls.append(name)
                return result
            return called

        self.seal.side_effect = record('seal', None)
        self.connect.side_effect = record('mount', {'fixture': object()})
        self.check.side_effect = record('roles', {'migration_version': 74})
        with patch('prototypes.assertion_memory.pg_launch_admission.verify_launch_admission',
                   side_effect=record('permit', mount_digest)) as permit:
            result = self.load(storage_preflight=True)

        self.assertEqual(calls, ['seal', 'permit', 'mount', 'roles'])
        identity = (self.environment['ASSERTION_RUNTIME_RELEASE'],
                    self.environment['ASSERTION_RUNTIME_GENERATION'])
        self.seal.assert_called_once_with(*identity)
        permit.assert_called_once_with(self.config, self.config.read_bytes(), identity)
        self.connect.assert_called_once_with('test', unix_only=True, expected_digest=mount_digest)
        blueprint, connections = self.check.call_args.args
        self.assertEqual(blueprint.postgres.migration_version, 74)
        self.assertIn('fixture', connections)
        self.assertEqual(result, {'migration_version': 74, 'review_only': True,
                                  'normal_product_admission': False})
        self.assertFalse((self.state/'instance').exists())

    def test_pg74_prod_is_refused_before_any_admission_checks(self):
        self.pg74_profile()
        self.profile['stage'] = 'prod'
        self.profile['storage']['postgres'].update(stage='prod', schema='pg72_data_prod')
        with self.assertRaisesRegex(ValueError, 'invalid Base storage configuration'):
            self.load(storage_preflight=True)
        self.seal.assert_not_called()
        self.connect.assert_not_called()
        self.check.assert_not_called()

    def test_pg74_bad_seal_stops_before_permit_and_database(self):
        self.pg74_profile()
        self.seal.side_effect = ValueError('sealed PostgreSQL manifest release identity differs')
        with patch('prototypes.assertion_memory.pg_launch_admission.verify_launch_admission') as permit:
            with self.assertRaisesRegex(ValueError, 'manifest release identity differs'):
                self.load(storage_preflight=True)
        permit.assert_not_called()
        self.connect.assert_not_called()
        self.check.assert_not_called()

    def test_pg74_bad_permit_stops_before_mount_and_database(self):
        self.pg74_profile()
        with patch('prototypes.assertion_memory.pg_launch_admission.verify_launch_admission',
                   side_effect=ValueError('PostgreSQL launch permit signature invalid')):
            with self.assertRaisesRegex(ValueError, 'permit signature invalid'):
                self.load(storage_preflight=True)
        self.connect.assert_not_called()
        self.check.assert_not_called()

    def test_pg74_bad_mount_stops_before_role_verification(self):
        self.pg74_profile()
        self.connect.side_effect = ValueError('PostgreSQL mount digest differs')
        with patch('prototypes.assertion_memory.pg_launch_admission.verify_launch_admission',
                   return_value='b'*64):
            with self.assertRaisesRegex(ValueError, 'mount digest differs'):
                self.load(storage_preflight=True)
        self.check.assert_not_called()

    def scoped_75_fixture(self):
        self.profile['pg_isolated_scope']['mode']='scoped_update'
        self.profile['storage']['postgres']['migration_version']=75
        self.profile['service']=dict(provider='codex',capture_app_server_socket='/run/fixture/app.sock',
                                     capture_app_server_workdir='/fixture')

    def test_pg75_rejects_unsigned_legacy_and_pg74_scope_before_database(self):
        self.scoped_75_fixture()
        with self.assertRaisesRegex(ValueError,'PG75 requires the signed isolated TEST'):
            self.load(isolated_postgres=True)
        self.profile['pg_launch_admission']=True
        self.profile['pg_isolated_scope']['mode']='variable_held'
        with self.assertRaisesRegex(ValueError,'PG75 requires the signed isolated TEST'):
            self.load(storage_preflight=True)
        self.profile['pg_isolated_scope']['mode']='scoped_update'
        self.profile['storage']['postgres']['migration_version']=74
        with self.assertRaisesRegex(ValueError,'PG75 requires the signed isolated TEST'):
            self.load(storage_preflight=True)
        self.seal.assert_not_called()
        self.connect.assert_not_called()

    def test_pg75_actions_profile_binds_mount_and_ledger_without_legacy_signer(self):
        self.scoped_75_fixture()
        self.profile['pg_release_attestation'] = True
        self.profile['storage']['postgres']['migration_version'] = 77
        self.profile['browser_service_host'] = 'base-internal'
        self.profile['public_origin'] = 'https://base.example.test'
        self.profile['hosted_sites'] = {'read_token':'1'*64,'effects_token':'2'*64}
        self.connect.return_value = {'scoped_update':object()}
        ledger = [(77,'c'*64)]
        with patch('prototypes.assertion_memory.pg_attested_release.verify',
                   return_value=('e'*64, ledger)) as verify:
            admitted = self.load()
            verify.assert_called_once_with(self.config.read_bytes(),*admitted.identity)
        self.seal.assert_not_called()
        self.connect.assert_called_once_with('test',unix_only=True,expected_digest='e'*64,scoped_update=True,
                                            mount=Path('/run/craft-pg75-test/base-postgres.json'),provisioned_test=True)
        self.assertEqual(self.check.call_args.kwargs['attested_ledger'],ledger)
        self.assertEqual(admitted.browser_service_host,'base-internal')

        self.assertEqual(admitted.sites_tokens, ('1'*64,'2'*64))
        self.assertNotIn('2'*64, repr(admitted))

    def test_legacy_pg_seal_does_not_admit_hosted_sites(self):
        self.scoped_75_fixture()
        self.profile['pg_launch_admission'] = True
        self.profile['hosted_sites'] = {'read_token':'1'*64,'effects_token':'2'*64}
        with self.assertRaisesRegex(ValueError, 'sealed private review cannot expose hosted routes'):
            self.load()
        self.connect.assert_not_called()

    def test_pg75_requires_review_seal_and_separate_verified_mount(self):
        self.scoped_75_fixture()
        self.profile['pg_launch_admission']=True
        self.seal.side_effect=ValueError('bad seal')
        with self.assertRaisesRegex(ValueError,'bad seal'):
            self.load()
        self.connect.assert_not_called()
        self.seal.side_effect=None
        self.connect.return_value={'scoped_update':object()}
        with patch('prototypes.assertion_memory.pg_launch_admission.verify_launch_admission',
                   return_value='e'*64) as permit:
            admitted=self.load()
        self.assertIsInstance(admitted,IsolatedPGSettings)
        self.assertEqual(admitted.mode,'scoped_update')
        permit.assert_called_once_with(self.config,self.config.read_bytes(),admitted.identity)
        self.connect.assert_called_once_with('test',unix_only=True,expected_digest='e'*64,scoped_update=True)
        self.check.assert_called_once()
        self.assertTrue(self.check.call_args.kwargs['scoped_update'])
