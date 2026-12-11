import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


class VisualEnvironmentTest(unittest.TestCase):
    def test_exact_existing_environment_before_any_deployment(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            gh = root / "gh"
            gh.write_text("""#!/bin/bash
case "$*" in
  'api repos/Bonzar/craft/environments/configured-release-visual-test-gitops')
    cat "$FIX/env" ;;
  'api --paginate --slurp repos/Bonzar/craft/environments/configured-release-visual-test-gitops/deployment-branch-policies?per_page=100')
    cat "$FIX/branch" ;;
  *) exit 1 ;;
esac
""")
            gh.chmod(0o755)
            env = dict(os.environ, PATH=f"{root}:{os.environ['PATH']}", FIX=str(root))
            reviewer = dict(type="required_reviewers", prevent_self_review=True,
                            reviewers=[dict(type="Team", reviewer=dict(id=42))])
            protected = dict(name="configured-release-visual-test-gitops", id=2,
                             deployment_branch_policy=dict(protected_branches=False,
                                                           custom_branch_policies=True),
                             protection_rules=[reviewer])

            def rules(name="main", kind="branch"):
                return [dict(total_count=1, branch_policies=[dict(name=name, type=kind)])]

            script = Path(__file__).with_name("visual-test-environment.sh")
            for i, (metadata, branches) in enumerate([
                (protected, rules()), (None, rules()), ("malformed", rules()),
                (dict(protected, protection_rules=[]), rules()),
                (dict(protected, protection_rules=[dict(reviewer, prevent_self_review=False)]), rules()),
                (dict(protected, protection_rules=[dict(reviewer, reviewers=[])]), rules()),
                (dict(protected, protection_rules=[dict(reviewer, reviewers=[dict(type="Bot")])]), rules()),
                (protected, rules("*")), (protected, rules(kind="tag")), (protected, []),
            ]):
                with self.subTest(index=i):
                    (root / "env").unlink(missing_ok=True)
                    if metadata is not None:
                        (root / "env").write_text(json.dumps(metadata))
                    (root / "branch").write_text(json.dumps(branches))
                    result = subprocess.run(["bash", str(script)], env=env, capture_output=True)
                    self.assertEqual(result.returncode == 0, i == 0, result.stderr)
                    self.assertEqual(result.stdout, b"")
