from hashlib import sha256
import json
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from .. import pg_sealed_profile as seal


SERVICE = 'tools/assertion-memory-hosted-mcp/monium-trace-collector/assertion-monium-traces@.service'
BASELINE = '0740d9145607597ad3595989878490fccf972233'
RELEASE = 'assertion-memory-v9.2.21'


class SealedProfilePaths(unittest.TestCase):
    def setUp(self):
        self.package = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.custody = self.package/'seal-review'
        self.entry = self.package/SERVICE
        self.entry.parent.mkdir(parents=True)
        self.entry.write_bytes(b'fixture')
        self.envelope = dict(release=RELEASE, stage='test', purpose='disconnected-private-review',
                             driver='3.2.13', identity=BASELINE,
                             files={SERVICE:sha256(b'fixture').hexdigest()})
        self.enterContext(patch.object(seal,'PACKAGE',self.package))
        self.enterContext(patch.object(seal,'CUSTODY',self.custody))
        self.enterContext(patch.object(seal,'_read',side_effect=self.read))
        self.signature = self.enterContext(patch.object(seal,'run',return_value=CompletedProcess([],0)))
        self.enterContext(patch.object(seal,'migration_pin'))

    def read(self,path,_limit):
        if path==self.custody/'receipt.json':
            return json.dumps(self.envelope).encode()
        if path in (self.custody/'receipt.sig',self.custody/'review-public.pem'):
            return b'fixture placeholder'
        return path.read_bytes()

    def verify(self):
        return seal.verify_seal(RELEASE,sha256(self.read(self.custody/'receipt.json',0)).hexdigest())

    def test_only_exact_template_has_an_exception(self):
        self.assertEqual(self.verify(),self.envelope)
        argv=self.signature.call_args.args[0]
        self.assertEqual(argv[:4],['/usr/bin/openssl','dgst','-sha256','-verify'])
        self.assertEqual(argv[-1],str(self.custody/'receipt.json'))
        for pathname in (SERVICE.replace('@.','@bad.'), 'tools/other/assertion-monium-traces@.service',
                         SERVICE.replace('collector/','collector/../monium-trace-collector/'),
                         '/'+SERVICE, SERVICE.replace('@','@@'), SERVICE.replace('tools/','prototypes/')):
            with self.subTest(pathname=pathname):
                self.assertFalse(seal.seal_manifest_path_allowed(pathname))

    def test_other_template_rejected_even_with_exact_coverage_and_digest(self):
        other=SERVICE.replace('@.','@different.')
        self.entry.rename(self.package/other)
        self.envelope['files'][other]=self.envelope['files'].pop(SERVICE)
        with self.assertRaisesRegex(ValueError,'manifest path differs'):
            self.verify()

    def test_exact_template_remains_covered(self):
        self.envelope['files'].clear()
        with self.assertRaisesRegex(ValueError,'file set differs'):
            self.verify()

    def test_exact_template_hash_still_checked(self):
        self.entry.write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError,'file digest differs'):
            self.verify()

    def test_existing_source_pin_still_required(self):
        self.envelope['identity']='a'*40
        with self.assertRaisesRegex(ValueError,'source pin differs'):
            self.verify()
        self.signature.assert_not_called()

    def test_receipt_digest_still_required(self):
        with self.assertRaisesRegex(ValueError,'manifest release identity differs'):
            seal.verify_seal(RELEASE,'0'*64)
        self.signature.assert_not_called()

    def test_invalid_signature_stops_seal(self):
        self.signature.return_value=CompletedProcess([],1)
        with self.assertRaisesRegex(ValueError,'signature invalid'):
            self.verify()


class FileCustody(unittest.TestCase):
    def test_exact_template_symlink_is_rejected_by_the_real_reader(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        target=root/'target'
        target.write_bytes(b'fixture')
        path=root/SERVICE
        path.parent.mkdir(parents=True)
        path.symlink_to(target)
        with self.assertRaisesRegex(ValueError,'package path redirected'):
            seal._read(path,1024)
