"""Test the exact candidate workflow shell with synthetic gh and docker."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[5]
WORKFLOW = ROOT / ".github/workflows/prepare-craft-release-image.yml"
PUBLISH = yaml.safe_load(WORKFLOW.read_text())["jobs"]["publish"]
SCRIPT = next(step["run"] for step in PUBLISH["steps"] if step.get("id") == "publish")


class PublishPreflight(unittest.TestCase):
    def test_publish_matrix(self):
        self.assertEqual(PUBLISH["if"], "${{ false }}")
        for product, package in (("base", "assertion-memory"),
                                 ("visual", "assertion-memory-visual")):
            good = dict(name=package, package_type="container", visibility="private",
                        repository={"full_name": "Bonzar/craft"})
            cases = [
                ("private", good, 0, None, None, True),
                ("public", good | {"visibility": "public"}, 0, None, None, False),
                ("missing", good, 1, None, None, False),
                ("unavailable", good, 2, None, None, False),
                ("malformed", "bad json", 0, None, None, False),
                ("unlinked", good | {"repository": None}, 0, None, None, False),
                ("other repo", good | {"repository": {"full_name": "Bonzar/other"}}, 0, None, None, False),
                ("wrong package", good | {"name": "other"}, 0, None, None, False),
                ("wrong destination", good, 0, "ghcr.io/bonzar/other:fixture", None, False),
                ("wrong runner repo", good, 0, None, "Bonzar/other", False),
            ]
            for label, metadata, status, tag, repo, allowed in cases:
                with self.subTest(product=product, case=label):
                    self.check_case(product, package, metadata, status, tag, repo, allowed)

    def check_case(self, product, package, metadata, status, tag, repo, allowed):
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            (root / "craft-verified-image").mkdir()
            (root / "craft-verified-image/image.tar.gz").write_bytes(b"fixture")
            executables = {
                "sha256sum": "cat >/dev/null",
                "gh": 'test "$*" = "api --hostname github.com users/Bonzar/packages/container/$PACKAGE" || exit 90\n'
                      'printf "%s\\n" "$METADATA"\nexit "$API_STATUS"',
                "docker": """case "$1" in
                  load|login) cat >/dev/null ;;
                  push) printf '%s\\n' "$*" >> "$PUSH_LOG" ;;
                  buildx) ;;
                  image)
                    if test "$3" = --format; then
                      case "$4" in *image.version*) echo "$RELEASE_TAG"; exit ;; esac
                      printf '%s\\n' "$LABEL_VALUE"
                    else printf '[{"RepoDigests":["ghcr.io/bonzar/%s@sha256:%s"]}]\\n' "$PACKAGE" "$LABEL_VALUE"
                    fi ;;
                  *) exit 91 ;;
                esac""",
            }
            for name, body in executables.items():
                mock = root / name
                mock.write_text("#!/bin/sh\nset -eu\n" + body + "\n")
                mock.chmod(0o755)
            log = root / "push.log"
            value = "a" * 64
            result = subprocess.run(
                ["bash", "-c", SCRIPT], capture_output=True, text=True,
                env=os.environ | {
                    "PATH": f"{root}:{os.environ['PATH']}", "RUNNER_TEMP": path,
                    "GITHUB_OUTPUT": str(root / "outputs"), "GITHUB_STEP_SUMMARY": str(root / "summary"),
                    "PRODUCT": product, "PACKAGE": package, "METADATA": metadata if isinstance(metadata, str) else json.dumps(metadata),
                    "API_STATUS": str(status), "PUSH_LOG": str(log), "LABEL_VALUE": value,
                    "IMAGE_TAG": tag or f"ghcr.io/bonzar/{package}:fixture", "RELEASE_TAG": "fixture",
                    "GITHUB_REPOSITORY": repo or "Bonzar/craft",
                    "GHCR_TOKEN": "synthetic", "GITHUB_ACTOR": "fixture",
                    "TRANSFER_SHA256": value, "PAYLOAD_SHA256": value, "SOURCE_SHA": value,
                },
            )
            self.assertEqual(log.exists(), allowed, result.stderr)
            self.assertEqual(result.returncode == 0, allowed, result.stderr)
            if allowed:
                self.assertEqual(log.read_text(), f"push ghcr.io/bonzar/{package}:fixture\n")
            else:
                self.assertIn("GHCR publication blocked:", result.stderr)


if __name__ == "__main__":
    unittest.main()
