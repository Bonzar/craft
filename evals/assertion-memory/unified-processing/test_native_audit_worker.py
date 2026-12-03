import json
import tempfile
from pathlib import Path
import unittest

from autocapture_replay import FIXTURE
from isolated_model_attempt_evidence import _case
from native_audit_worker import canonical_synthetic_dir

class AllNativeScenariosUseAudit(unittest.TestCase):
    def test_registered_audit_covers_every_official_native_scenario(self):
        names = list(json.loads(FIXTURE.read_text(encoding="utf-8")))
        self.assertEqual(len(names), 11)
        for name in names:
            session, batches = _case(FIXTURE,name)
            self.assertEqual(session,"autocapture-fictional-"+name)
            self.assertTrue(batches and all(batches))

    def test_ordinary_local_path_cannot_enable_text_audit(self):
        with tempfile.TemporaryDirectory() as work:
            with self.assertRaises(ValueError):
                canonical_synthetic_dir(Path(work))

if __name__=="__main__":
    unittest.main()
