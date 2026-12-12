"""Offline publication identity and archive bootstrap guards."""
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
TAG = "craft-platform-manager-v1.2.3"
SOURCE = "1" * 40
PAYLOAD = "2" * 64
spec = importlib.util.spec_from_file_location("archive", HERE / "verify-manager-release-archive.py")
archive = importlib.util.module_from_spec(spec)
spec.loader.exec_module(archive)


def digest(s):
    return hashlib.sha256(s).hexdigest()


class ManagerArchive(unittest.TestCase):
    def make_archive(self, p, arch="amd64", image_source=SOURCE, extras=False):
        files = {}
        def blob(raw):
            digest_value = digest(raw)
            name = "blobs/sha256/" + digest_value
            files[name] = raw
            return dict(size=len(raw), digest="sha256:" + digest_value), name
        config, config_name = blob(json.dumps(dict(os="linux", architecture=arch, config=dict(
            Entrypoint=["/usr/local/bin/craft-manager"],
            Labels={"org.opencontainers.image.revision": image_source, "org.opencontainers.image.version": TAG,
                    "io.github.bonzar.craft.payload.sha256": PAYLOAD}))).encode())
        layer, layer_name = blob(b"fake layer")
        manifest, _ = blob(json.dumps(dict(config=config, layers=[layer])).encode())
        manifest["platform"] = dict(architecture=arch, os="linux")
        files["index.json"] = json.dumps(dict(manifests=[manifest] * (2 if extras else 1))).encode()
        files["manifest.json"] = json.dumps([dict(Config=config_name, Layers=[layer_name],
                                                  RepoTags=["craft-platform-manager:" + TAG])]).encode()
        with tarfile.open(p,"w:gz") as t:
            for name, data in files.items():
                member = tarfile.TarInfo(name)
                member.size = len(data)
                t.addfile(member, io.BytesIO(data))
        return digest(p.read_bytes())

    def test_receipt_binds_archive_platform_and_source(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "craft-platform-manager-linux-amd64.tar.gz"
            expected = self.make_archive(p)
            receipt = archive.verify(p, SOURCE, TAG, PAYLOAD, expected, "23")
            self.assertEqual(receipt["transfer_sha256"], expected)
            self.assertEqual(receipt["platform"], "linux/amd64")
            self.assertEqual(receipt["source_sha"], SOURCE)
            self.assertEqual(receipt["draft_release_id"], 23)
            self.assertNotEqual(receipt["manifest_digest"], receipt["config_digest"])
            with self.assertRaises(ValueError):
                archive.verify(p, SOURCE, TAG, PAYLOAD, "b" * 64, "23")
            for changes in (dict(arch="arm64"), dict(extras=True), dict(image_source="a" * 40)):
                with self.subTest(changes=changes):
                    expected = self.make_archive(p, **changes)
                    with self.assertRaises(ValueError):
                        archive.verify(p, SOURCE, TAG, PAYLOAD, expected, "23")

    def test_bad_transfer_or_missing_portainer_exits_before_docker(self):
        path = HERE / "coolify/bootstrap/manager/start.sh"
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            docker = root / "docker"
            docker.write_text('#!/bin/sh\ntouch "$DOCKER_EFFECT"\nexit 91\n')
            docker.chmod(0o755)
            (root / "private.json").write_text("{}")
            m = root / "manager.tar"
            p = root / "portainer.tar"
            m.write_text("test manager")
            p.write_text("test Portainer")
            effect = root / "unexpected"
            env = {
                "PATH": f"{d}:{os.environ['PATH']}", "DOCKER_EFFECT": str(effect),
                "CRAFT_MANAGER_CONFIG_FILE": str(root / "private.json"),
                "CRAFT_MANAGER_PREBUILT_ARCHIVE": str(m),
                "CRAFT_MANAGER_PREBUILT_IMAGE": "craft-platform-manager:" + TAG,
                "CRAFT_MANAGER_PREBUILT_ID": "sha256:" + "d" * 64,
                "CRAFT_MANAGER_PREBUILT_ARCHIVE_SHA256": digest(m.read_bytes()),
                "CRAFT_PORTAINER_ARCHIVE": str(p),
                "CRAFT_PORTAINER_ARCHIVE_SHA256": digest(p.read_bytes()),
            }
            for changes in ({"CRAFT_MANAGER_PREBUILT_ARCHIVE_SHA256": "f" * 64},
                            {"CRAFT_PORTAINER_ARCHIVE_SHA256": "f" * 64},
                            {"CRAFT_PORTAINER_ARCHIVE": ""},
                            {"CRAFT_MANAGER_PREBUILT_IMAGE": "", "CRAFT_MANAGER_PREBUILT_ARCHIVE": "",
                             "CRAFT_MANAGER_PREBUILT_ARCHIVE_SHA256": ""},
                            {"CRAFT_MANAGER_PREBUILT_ID": ""}):
                with self.subTest(changes=changes):
                    effect.unlink(missing_ok=True)
                    proc = subprocess.run(["bash", path], env=env | changes, capture_output=True)
                    self.assertNotEqual(proc.returncode, 0)
                    self.assertFalse(effect.exists())

    def test_stock_launcher_uses_prebuilt_image_and_refuses_an_absent_image(self):
        path = HERE / "coolify/bootstrap/manager/start.sh"
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            docker = root / "docker"
            docker.write_text("""#!/bin/sh
set -eu
printf '%s\\n' "$*" >> "$TRACE"
case "$1" in
  image)
    [ "$IMAGE_AVAILABLE" = yes ] || exit 1
    printf '%s linux/amd64\\n' "$CRAFT_MANAGER_PREBUILT_ID" ;;
  inspect) printf '%s\\n' "$CRAFT_MANAGER_PREBUILT_ID" ;;
  compose)
    case "$*" in
      *" up -d --no-build --pull never"*|*" exec -T manager "*) ;;
      *" ps -q manager") printf 'synthetic-manager\\n' ;;
      *) exit 91 ;;
    esac ;;
  *) exit 92 ;;
esac
""")
            docker.chmod(0o755)
            config = root / "private.json"
            config.write_text("{}")
            trace = root / "trace"
            env = {
                "PATH": f"{d}:{os.environ['PATH']}", "TRACE": str(trace),
                "CRAFT_MANAGER_CONFIG_FILE": str(config),
                "CRAFT_MANAGER_PREBUILT_IMAGE": "craft-platform-manager:" + TAG,
                "CRAFT_MANAGER_PREBUILT_ID": "sha256:" + "d" * 64,
            }
            for available in ("yes", "no"):
                with self.subTest(available=available):
                    trace.write_text("")
                    result = subprocess.run(["bash", path], env=env | {"IMAGE_AVAILABLE": available},
                                            capture_output=True, timeout=10)
                    commands = trace.read_text().splitlines()
                    if available == "yes":
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertEqual(sum(" up -d --no-build --pull never" in call for call in commands), 2)
                    else:
                        self.assertNotEqual(result.returncode, 0)
                        self.assertEqual(len(commands), 1)
                        self.assertTrue(commands[0].startswith("image inspect "))

    def test_immutable_policy_token_is_scoped_and_not_published(self):
        workflow = (REPO / ".github/workflows/release-craft-service.yml").read_text()
        policy = workflow.split("  manager_immutable_policy:\n")[1].split("  draft:\n")[0]
        self.assertIn("inputs.product == 'manager'", policy)
        self.assertIn("github.ref == 'refs/heads/main' && github.ref_protected && github.run_attempt == 1", policy)
        self.assertIn("github.event_name == 'workflow_dispatch'", policy)
        self.assertIn("inputs.recover_failed_run != ''", policy)
        self.assertIn("repositories: craft", policy)
        self.assertEqual([line.strip() for line in policy.splitlines() if "permission-" in line],
                         ["permission-administration: read"])
        self.assertIn("permissions: {}", policy)
        self.assertIn("skip-token-revoke: false", policy)
        self.assertIn("gh api --method GET repos/Bonzar/craft/immutable-releases", policy)
        self.assertNotIn("actions/checkout", policy)
        archive_job = workflow.split("  finalize_manager_archive:\n")[1].split("  promote:\n")[0]
        self.assertNotIn("policy-token", archive_job)
        self.assertIn("needs.manager_immutable_policy.outputs.verified", archive_job)

    def test_manager_policy_gate_precedes_draft_and_preserves_skipped_apps(self):
        workflow = (REPO / ".github/workflows/release-craft-service.yml").read_text()
        policy = workflow.split("  manager_immutable_policy:\n")[1].split("  draft:\n")[0]
        draft = workflow.split("  draft:\n")[1].split("  prepare:\n")[0]
        self.assertNotIn("    needs:", policy)
        self.assertIn("    needs: manager_immutable_policy\n", draft)
        gate = " ".join(line.strip() for line in
                        draft.split("    if: >-\n")[1].split("((inputs.product == 'manager' && github.event_name", 1)[0].splitlines()).strip()
        self.assertTrue(gate.endswith(" &&"))
        # Evaluate the closed dependency prefix of the actual workflow.
        # GitHub's explicit always() disables implicit success() for skipped needs;
        # the remaining event, actor, protected-ref and first-attempt gates stay intact.
        for product, result, verified, cancelled, recovery, expected in (
            ("base", "skipped", "", False, "", True),
            ("visual", "skipped", "", False, "", True),
            ("manager", "success", "true", False, "", True),
            ("manager", "success", "", False, "", False),
            ("manager", "failure", "", False, "", False),
            ("manager", "skipped", "true", False, "", False),
            ("manager", "cancelled", "true", True, "", False),
            ("manager", "success", "true", True, "", False),
            ("base", "failure", "", False, "", False),
            ("visual", "success", "true", False, "", False),
            ("visual", "skipped", "", True, "", False),
            ("base", "success", "true", False, "9", True),
            ("visual", "success", "true", False, "9", True),
            ("base", "success", "", False, "9", False),
            ("visual", "failure", "", False, "9", False),
            ("base", "skipped", "", False, "9", False),
            ("visual", "success", "true", True, "9", False),
        ):
            with self.subTest(product=product, result=result, verified=verified, cancelled=cancelled, recovery=recovery):
                expr = gate[:-3].replace("always()", "True").replace("!cancelled()", str(not cancelled))
                expr = expr.replace("inputs.product", repr(product))
                expr = expr.replace("inputs.recover_failed_run", repr(recovery))
                expr = expr.replace("needs.manager_immutable_policy.result", repr(result))
                expr = expr.replace("needs.manager_immutable_policy.outputs.verified", repr(verified))
                self.assertEqual(eval(expr.replace("&&", "and").replace("||", "or"), {"__builtins__": {}}), expected)

    def test_manager_path_never_uses_app_publish_or_deploy(self):
        prepare = (REPO / ".github/workflows/prepare-craft-release-image.yml").read_text()
        workflow = (REPO / ".github/workflows/release-craft-service.yml").read_text()
        self.assertIn("  publish:\n    if: inputs.product != 'manager'", prepare)
        finalize = workflow.split("  finalize:\n", 1)[1].split("    runs-on:", 1)[0]
        self.assertIn("needs: [draft, prepare]", finalize)
        self.assertIn("inputs.product != 'manager'", finalize)
        job = workflow.split("  finalize_manager_archive:\n")[1].split("  promote:\n")[0]
        self.assertNotIn("packages: write", job)
        self.assertIn("seal-manager-draft.sh", job)
        self.assertIn("inputs.product == 'base' || inputs.product == 'visual'", workflow.split("  deliver_test_git:")[1])


if __name__=="__main__":
    unittest.main()
