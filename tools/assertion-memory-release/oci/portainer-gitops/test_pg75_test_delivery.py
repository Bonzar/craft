import json
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

from pg75_delivery_contract import EXPECTED_STORAGE, PG_TEST_BINDS, require_pg_test_layout
from pg75_test_smoke import verify_readback, verify_running


IMAGE='ghcr.io/bonzar/assertion-memory@sha256:'+'b'*64
SOURCE='c'*40


class PG75Delivery(unittest.TestCase):
    def test_stage_binds_and_explicit_backend_required(self):
        configuration='ASSERTION_RUNTIME_CONFIG=/run/craft-base-settings.json'
        svc=dict(environment=[configuration],volumes=[])
        with self.assertRaisesRegex(ValueError,'bind missing'):
            require_pg_test_layout(svc)
        svc['volumes']=[dict(type='bind',target=target,read_only=True,
                             bind={'create_host_path':False},
                             source='/run/craft-runtime/test/base/'+relative)
                        for target,relative in PG_TEST_BINDS.items()]
        with self.assertRaisesRegex(ValueError,'explicitly require'):
            require_pg_test_layout(svc)
        svc['environment'].append(EXPECTED_STORAGE)
        require_pg_test_layout(svc)
        svc['volumes'][-1]['source']=svc['volumes'][-1]['source'].replace('/test/','/prod/')
        with self.assertRaisesRegex(ValueError,'bind missing'):
            require_pg_test_layout(svc)

    def test_preflight_rejects_sqlite(self):
        socket=Path('/safe/test/socket')
        target=[dict(Image='exact',HostConfig={'NetworkMode':'none'},State={'Running':True},
                     Mounts=[dict(Destination='/run/craft-base-postgres',Type='bind',Source=str(socket),RW=False)])]
        image=[dict(Id='exact',RepoDigests=[IMAGE],
                    Config={'Labels':{'org.opencontainers.image.revision':SOURCE}})]
        with patch('pg75_test_smoke.subprocess.run') as signature, patch('pg75_test_smoke.output',
                side_effect=map(json.dumps,[target,image,{'stage':'test','backend':'sqlite'}])):
            with self.assertRaisesRegex(ValueError,'did not preflight'):
                verify_running('a'*64,IMAGE,SOURCE,socket)
            self.assertTrue(signature.call_args.kwargs['check'])

    def test_fresh_connection_checks_exact_quote_and_prior(self):
        connect=MagicMock()
        db=connect.return_value.__enter__.return_value
        quote={'event_id':'event','meaning':'correction','span':{'start':0,'end':10}}
        link={'thought_id':'thought','version':1}
        db.execute.return_value.fetchone.return_value=('assertion_pg75_sol_fixture',True)
        db.execute.return_value.fetchall.return_value=[(1,2,{'bases':[quote,link]},'completed',None)]
        verify_readback(connect,'event','thought','correction')
        connect.assert_called_once()
        quote['span']['end']=9
        with self.assertRaisesRegex(ValueError,'provenance'):
            verify_readback(connect,'event','thought','correction')
