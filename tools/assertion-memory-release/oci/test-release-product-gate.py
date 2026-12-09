"""Offline execution of the actual release admission step with fake GH API pages."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import textwrap
import unittest

WORKFLOW = Path(__file__).resolve().parents[3] / ".github/workflows/release-craft-service.yml"
HEAD = "a" * 40
NAME = "Validate generated release PR (base)"
RUN = dict(id=42, head_sha=HEAD, event="pull_request", status="completed", conclusion="success")
JOB = dict(name="service (base) / " + NAME, status="completed", conclusion="success")


class ProductGate(unittest.TestCase):
    def gate(self, runs, jobs):
        block = WORKFLOW.read_text().split("      - name: Require the successful product gate", 1)[1]
        script = textwrap.dedent(block.split("        run: |\n", 1)[1].split("      - id: release", 1)[0])
        with tempfile.TemporaryDirectory() as d:
            fake = Path(d) / "gh"
            fake.write_text("""#!/bin/bash
set -eu
[[ "$1" == api && "$3" == --paginate ]]
case "$2" in
  "repos/Bonzar/craft/actions/workflows/release-please.yml/runs?event=pull_request&head_sha=$EXPECTED_HEAD")
    printf '%s\\n' "$RUNS"; exit "$RUNS_RC";;
  repos/Bonzar/craft/actions/runs/42/jobs)
    printf '%s\\n' "$JOBS"; exit "$JOBS_RC";;
  *) exit 99;;
esac
""")
            fake.chmod(0o700)
            env = {**os.environ, "PATH": f"{d}:{os.environ['PATH']}", "EXPECTED_HEAD": HEAD,
                   "PRODUCT": "base", "RUNS": '\n'.join(json.dumps({"workflow_runs": page}) for page in runs),
                   "JOBS": json.dumps({"jobs": jobs or []}), "RUNS_RC": "0" if runs else "1",
                   "JOBS_RC": "0" if jobs is not None else "1"}
            return subprocess.run(["bash", "-c", script], env=env, capture_output=True).returncode

    def test_exact_product_success_on_later_page(self):
        self.assertEqual(self.gate([[], [RUN]], [JOB]), 0)

    def test_no_matching_run(self):
        for fields in [{"head_sha": "b" * 40}, {"event": "push"},
                       {"status": "in_progress"}, {"conclusion": "failure"}]:
            with self.subTest(fields=fields):
                self.assertNotEqual(self.gate([[{**RUN, **fields}]], [JOB]), 0)
        self.assertNotEqual(self.gate([[]], [JOB]), 0)

    def test_wrong_or_unfinished_validator(self):
        for fields in [{"name": NAME.replace("base", "visual")},
                       {"name": "Not " + NAME}, {"status": "in_progress"},
                       {"conclusion": "failure"}]:
            with self.subTest(fields=fields):
                self.assertNotEqual(self.gate([[RUN]], [{**JOB, **fields}]), 0)

    def test_api_error_fails_closed(self):
        self.assertNotEqual(self.gate([], [JOB]), 0)
        self.assertNotEqual(self.gate([[RUN]], None), 0)


if __name__ == "__main__":
    unittest.main()
