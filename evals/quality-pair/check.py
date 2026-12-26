"""Black-box regression through run.py and independent gate controls."""
from itertools import product
import json
from pathlib import Path
import subprocess
import sys
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import judge


def invoke(mode, data=b"", code=0):
    p = subprocess.run([sys.executable, "-I", "-B", str(HERE / "run.py"), mode],
                       input=data, capture_output=True, timeout=5)
    if p.returncode != code or p.stderr or (code and p.stdout):
        raise AssertionError("entry point failed or leaked output")
    if not code:
        return json.loads(p.stdout)


class Replay(unittest.TestCase):
    def test_offline(self):
        actual = invoke("offline")
        self.assertEqual(actual, invoke("offline"))
        self.assertEqual(actual["metrics"], {
            "A": {"correct": 5, "duplicates": 4},
            "B": {"correct": 5, "duplicates": 0}})
        self.assertEqual(actual["descriptive"], "B")

    def test_shadow(self):
        for slots in product("012", repeat=4):
            result = invoke("shadow", ("".join(slots) + "\n").encode())
            extra = sum(max(slots.count(i)-1, 0) for i in "12")
            self.assertEqual(result["metrics"], {
                "A": {"correct": 1, "duplicates": extra},
                "B": {"correct": 1, "duplicates": 0}})
            self.assertEqual(result["descriptive"], "B" if extra else "tie")

    def test_drop(self):
        for data in (b"", b"1234\n", b"1211\nX", b"1211\n1211\n",
                     b'{"text":"fixture"}', b"0"*100, b"\xff"):
            invoke("shadow", data, 2)
        invoke("live", code=2)

    def test_gate(self):
        self.assertFalse(judge.score([1, 1], [1, 2])[0])
        self.assertFalse(judge.score([1, 2], [1])[0])
        self.assertEqual(judge.verdict({
            "A": dict(correct=1, duplicates=2),
            "B": dict(correct=0, duplicates=0)}, 1), "inconclusive")


if __name__ == "__main__":
    unittest.main()
