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
                         ["base", "visual", "sample"])

    def test_each_generated_pr_selects_exactly_one_product(self):
        for record in self.records:
            branch = "release-please--branches--main--components--" + record["component"]
            with self.subTest(product=record["product"]):
                selected = routing.select(self.records, "pull_request", branch, "Bonzar/craft")
                self.assertEqual([item["product"] for item in selected], [record["product"]])
                self.assertEqual(routing.select(self.records, "pull_request", branch, "fork/craft"), [])

    def test_old_paired_pr_has_no_release_job(self):
        self.assertEqual(routing.select(self.records, "pull_request",
                                        "release-please--branches--main", "Bonzar/craft"), [])


if __name__ == "__main__":
    unittest.main()
