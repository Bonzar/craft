from hashlib import sha256
import json
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

from advance import advance
from pg75_delivery_contract import EXPECTED_STORAGE, PG_SERVICES, SETTINGS
from pg75_evidence import NAMES, encode
from pg75_test_smoke import verify_readback, verify_running


MANIFEST=b'{"schemaVersion":2}'
IMAGE='ghcr.io/bonzar/assertion-memory@sha256:'+sha256(MANIFEST).hexdigest()
OLD_IMAGE='ghcr.io/bonzar/assertion-memory@sha256:'+'b'*64
SOURCE='c'*40


class PG75Delivery(unittest.TestCase):
    def test_first_delivery_bootstraps_evidence_and_postgres_in_one_projection(self):
        tag = 'assertion-memory-v9.3.3'
        receipt = dict(repo='Bonzar/craft',product='base',release_tag=tag,source_sha=SOURCE,
                       image=IMAGE,image_digest=IMAGE.rsplit('@',1)[1],anonymous_pull='PASS',
                       storage_profile_test=dict(stage='test',authorization='base-actions-v1',
                           profile='scoped_update',ledger_version=78,source_sha=SOURCE,
                           image_digest=IMAGE.rsplit('@',1)[1],config_sha256='c'*64))
        proof = dict(zip(NAMES,map(encode,(json.dumps(receipt).encode(),MANIFEST,b'{}\n',b'{}\n'))))
        service = dict(image=OLD_IMAGE,labels={'io.bonzar.craft.release':'assertion-memory-v9.3.2',
                                               'io.bonzar.craft.source':'a'*40},
                       environment=['ASSERTION_RUNTIME_CONFIG=/run/craft-base-settings.json'],
                       volumes=[SETTINGS])
        fixture = dict(services=dict(base=service))
        raw = json.dumps(fixture).encode()
        updated = advance(raw,'base',tag,SOURCE,IMAGE,pg75_evidence=proof)
        services = json.loads(updated)['services']
        self.assertEqual(set(services),PG_SERVICES)
        self.assertEqual(services['base']['image'],IMAGE)
        self.assertIn(EXPECTED_STORAGE,services['base']['environment'])
        self.assertEqual(services['base-pg-init']['depends_on']['base-pg-proof'],
                         {'condition':'service_completed_successfully'})
        self.assertEqual(services['base-pg']['network_mode'],'none')
        self.assertTrue(all(mount['read_only'] for mount in services['base']['volumes']))
        self.assertEqual(advance(updated,'base',tag,SOURCE,IMAGE,pg75_evidence=proof),updated)
        bad = proof | {'oci-manifest.json':encode(b'different')}
        with self.assertRaisesRegex(ValueError,'exact release'):
            advance(raw,'base',tag,SOURCE,IMAGE,pg75_evidence=bad)
        service['volumes'] = [SETTINGS | {'source':SETTINGS['source'].replace('/test/','/prod/')}]
        with self.assertRaisesRegex(ValueError,'protected Base TEST settings'):
            advance(json.dumps(fixture).encode(),'base',tag,SOURCE,IMAGE,pg75_evidence=proof)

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
