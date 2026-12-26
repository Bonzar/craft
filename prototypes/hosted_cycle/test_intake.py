import unittest
from intake import triage, revision


class IntakeTests(unittest.TestCase):
    def test_no_busywork_or_personal_tasks(self):
        idle = {"team":{"action":"idle"}}
        self.assertEqual(triage(idle,[],set())["action"],"idle")
        signal = dict(kind="opportunity",metric="dependency_mismatch",
                      observations=1,evidence=revision())
        self.assertEqual(triage(idle,[signal],set())["action"],"idle")
        signal["observations"] = 2
        self.assertEqual(triage(idle,[signal],set())["action"],"triage")
        self.assertEqual(triage(idle,[signal],{signal["evidence"]})["action"],"idle")
        with self.assertRaises(ValueError):
            triage(idle,[dict(signal,title="personal")],set())

    def test_dependency_drift_after_completion(self):
        from unittest.mock import patch
        from intake import discover
        import tempfile
        from manager import Storage
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch("intake.storage", return_value=Storage(folder, "test")))
        with patch("intake.tick",return_value={"finished":{"action":"idle","requires_probe":True}}),              patch("intake.dependency_mismatch",return_value=True):
            self.assertEqual(discover(["finished"])["signal"]["metric"],"dependency_mismatch")
