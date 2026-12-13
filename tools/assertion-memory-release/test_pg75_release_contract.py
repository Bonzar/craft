import json
from pathlib import Path, PurePosixPath
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from pg75_release_preflight import canonical, migration_ledger
from pg75_release_readback import verify


class ReleaseContract(unittest.TestCase):
    def test_ledger_requires_contiguous_versions(self):
        names = {PurePosixPath(f'prototypes/assertion_memory/db_adapters/postgres_migrations/{i:04}_test.sql'): 'a'*64
                 for i in range(1, 76)}
        self.assertEqual(len(migration_ledger(names)), 75)
        del names[next(iter(names))]
        with self.assertRaises(ValueError):
            migration_ledger(names)

    def test_reviewed_signed_subjects_and_rejections(self):
        src, signer = 'a'*40, 'b'*40
        digest = 'sha256:' + 'c'*64
        expected = dict(schema_version=1, purpose='base-storage-profile-preflight', stage='test',
                        product='base', profile='scoped_update', source_sha=src, image_digest=digest,
                        ledger_version=75, qualification='live-postgresql-pass',
                        **{k: 'd'*64 for k in ('payload_sha256', 'payload_manifest_sha256',
                                              'ledger_sha256', 'observed_seal_sha256',
                                              'native_evaluation_sha256')})
        standard = dict(repo='Bonzar/craft', product='base', source_sha=src,
                        image='ghcr.io/bonzar/assertion-memory@' + digest, image_digest=digest,
                        payload_sha256=expected['payload_sha256'])
        with tempfile.TemporaryDirectory() as directory:
            evidence, receipt = (Path(directory) / name for name in ('evidence', 'receipt'))
            evidence.write_bytes(canonical(expected))
            receipt.write_bytes(canonical(dict(standard, storage_profile_test=expected)))
            with patch('pg75_release_readback.subprocess.run') as call:
                verify(receipt, evidence, src, signer)
                self.assertEqual(call.call_count, 2)
                for index, workflow in enumerate(('release-craft-service.yml',
                                                  'prepare-craft-release-image.yml')):
                    args = call.call_args_list[index].args[0]
                    self.assertIn('Bonzar/craft/.github/workflows/' + workflow, args)
                    self.assertEqual(args[args.index('--source-digest')+1], src)
                    self.assertEqual(args[args.index('--signer-digest')+1], signer)
                    self.assertIn('--deny-self-hosted-runners', args)
                    self.assertTrue(call.call_args_list[index].kwargs['check'])
                call.side_effect = subprocess.CalledProcessError(1, 'gh')
                with self.assertRaises(subprocess.CalledProcessError):
                    verify(receipt, evidence, src, signer)
                call.reset_mock()
                for key, value in [('stage', 'prod'), ('ledger_version', 74),
                                   ('source_sha', signer), ('image_digest', 'sha256:'+'e'*64),
                                   ('observed_seal_sha256', None), ('qualification', 'pending')]:
                    with self.subTest(key=key):
                        receipt.write_bytes(canonical(dict(standard, storage_profile_test=dict(expected, **{key: value}))))
                        with self.assertRaises(ValueError):
                            verify(receipt, evidence, src, signer)
                receipt.write_text(json.dumps(dict(standard, storage_profile_test=expected)))
                with self.assertRaises(ValueError):
                    verify(receipt, evidence, src, signer)
                call.assert_not_called()
