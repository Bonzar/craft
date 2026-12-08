import importlib.util
import json
from pathlib import Path
import unittest

module_path = Path(__file__).with_name("release-service-matrix.py")
spec = importlib.util.spec_from_file_location("routing", module_path)
routing = importlib.util.module_from_spec(spec)
spec.loader.exec_module(routing)
repo = module_path.resolve().parents[3]


class ServiceRoutingTest(unittest.TestCase):
    def setUp(self):
        self.records = json.loads((repo / ".github/release-services/catalog.json").read_text())
        self.records.append({
            "product": "sample", "component": "sample-product", "path": "tools/sample",
            "image": "ghcr.io/bonzar/sample-product", "dockerfile": "tools/sample/Dockerfile",
            "health": "sample-health", "rollout": ["test", "prod"],
        })

    def test_third_product_joins_without_a_new_dispatcher(self):
        self.assertEqual([r["product"] for r in routing.select(self.records, "push")],
                         ["base", "visual", "manager", "sample"])

    def test_each_generated_pr_selects_exactly_one_product(self):
        for record in self.records:
            branch = "release-please--branches--main--components--" + record["component"]
            with self.subTest(product=record["product"]):
                selected = routing.select(self.records, "pull_request", branch, "Bonzar/craft")
                self.assertEqual([item["product"] for item in selected], [record["product"]])
                self.assertEqual(routing.select(self.records, "pull_request", branch, "fork/craft"), [])

    def test_protected_event_routes_only_the_manager(self):
        for record in self.records:
            product = record["product"]
            branch = "release-please--branches--main--components--" + record["component"]
            result = routing.select(self.records, "pull_request_target", branch, "Bonzar/craft")
            self.assertEqual([row["product"] for row in result], ["manager"] if product == "manager" else [])
            self.assertEqual(routing.select(self.records, "pull_request_target", branch, "fork/craft"), [])
        self.assertEqual(routing.select(self.records, "pull_request_target", "main", "Bonzar/craft"), [])

    def test_manager_uses_protected_base_only(self):
        root = (repo / ".github/workflows/release-please.yml").read_text()
        self.assertIn("  pull_request_target:\n    types: [closed]\n    branches: [main]", root)
        self.assertIn("github.event_name == 'pull_request_target' && github.sha", root)
        self.assertNotIn("github.event.pull_request.head.sha", root.split("  discover:\n",1)[1].split("  service:",1)[0])
        workflow = (repo / ".github/workflows/release-craft-service.yml").read_text()
        policy = workflow.split("  manager_immutable_policy:\n",1)[1].split("  draft:",1)[0]
        self.assertIn("github.event_name == 'pull_request_target'", policy)
        self.assertIn("github.event.pull_request.user.login == 'bonzar-craft-release[bot]'", policy)
        self.assertIn("github.ref_protected && github.run_attempt == 1", policy)
        self.assertIn("github.sha == github.event.pull_request.merge_commit_sha", policy)
        draft = workflow.split("  draft:\n",1)[1].split("  prepare:",1)[0]
        self.assertIn("inputs.product != 'manager' && github.event_name == 'pull_request'", draft)

    def test_manager_cannot_acquire_a_rollout_profile(self):
        manager = next(record for record in self.records if record["product"] == "manager")
        for changed in (
            {"rollout": ["test", "prod"]},
            {"product": "visual-independent"},
            {"component": "other", "image": "ghcr.io/bonzar/other"},
        ):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                routing.select([manager | changed], "push")
        workflow = (repo / ".github/workflows/release-craft-service.yml").read_text()
        delivery = workflow.split("  deliver_test_git:\n", 1)[1]
        self.assertIn("(inputs.product == 'base' || inputs.product == 'visual')", delivery)
        self.assertNotIn("inputs.product == 'manager'", delivery)
        self.assertIn("inputs.product == 'manager' && github.event.repository.private == false", workflow)
        prepare = (repo / ".github/workflows/prepare-craft-release-image.yml").read_text()
        self.assertIn("  publish:\n    if: inputs.product != 'manager'", prepare)
        self.assertIn("  finalize:\n    needs: [draft, prepare]\n    if: inputs.product != 'manager'", workflow)
        self.assertIn("  promote:\n    needs: [draft, prepare, finalize]", workflow)

    def test_manager_sealed_context_rejects_an_extra_input(self):
        manager = repo / routing.MANAGER_SOURCE
        verify_spec = importlib.util.spec_from_file_location("manager_pin", manager / "verify-release-inputs.py")
        verify = importlib.util.module_from_spec(verify_spec)
        verify_spec.loader.exec_module(verify)
        rows = (manager / "release-inputs.sha256").read_text()
        verify.verify(rows)
        with self.assertRaises(ValueError):
            verify.verify(rows + "a" * 64 + "  instance/config.json\n")
        with self.assertRaises(ValueError):
            verify.verify(("a" if rows[0] != "a" else "b") + rows[1:])

    def test_old_paired_pr_has_no_release_job(self):
        self.assertEqual(routing.select(self.records, "pull_request",
                                        "release-please--branches--main", "Bonzar/craft"), [])


if __name__ == "__main__":
    unittest.main()
