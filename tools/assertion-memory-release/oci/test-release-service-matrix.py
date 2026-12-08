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

    def test_manager_push_checks_exact_bot_merge(self):
        from copy import deepcopy
        source, head = "a" * 40, "b" * 40
        valid = {
            "state": "closed", "merged_at": "2026-12-08T00:00:00Z",
            "merge_commit_sha": source, "user": {"login": "bonzar-craft-release[bot]"},
            "base": {"ref": "main", "repo": {"full_name": "Bonzar/craft"}},
            "head": {"ref": "release-please--branches--main--components--craft-platform-manager",
                     "repo": {"full_name": "Bonzar/craft"}, "sha": head},
            "labels": [{"name": "autorelease: pending"}],
        }
        self.assertEqual(routing.manager_release_head([valid], source), head)
        for field, value in (
            ("state", "open"), ("merged_at", None), ("merge_commit_sha", "c"*40),
            ("user", {"login": "other"}), ("labels", [{"name": "autorelease: tagged"}]),
        ):
            with self.subTest(field=field):
                self.assertEqual(routing.manager_release_head([valid | {field: value}], source), "")
        for field, child, value in (
            ("base", "ref", "dev"), ("head", "repo", {"full_name": "fork/craft"}),
            ("head", "ref", "release-please--branches--main--components--assertion-memory"),
            ("head", "sha", "not-a-sha"),
        ):
            changed = deepcopy(valid)
            changed[field][child] = value
            with self.subTest(field=field, child=child):
                self.assertEqual(routing.manager_release_head([changed], source), "")
        with self.assertRaises(ValueError):
            routing.manager_release_head([valid, valid], source)

    def test_manager_uses_protected_main_push_only(self):
        root = (repo / ".github/workflows/release-please.yml").read_text()
        self.assertNotIn("pull_request_target:", root)
        self.assertIn("repos/Bonzar/craft/commits/$GITHUB_SHA/pulls", root)
        self.assertIn("github.event_name == 'push' && github.ref == 'refs/heads/main'", root)
        self.assertIn("github.ref_protected && github.run_attempt == 1", root)
        workflow = (repo / ".github/workflows/release-craft-service.yml").read_text()
        policy = workflow.split("  manager_immutable_policy:\n",1)[1].split("  draft:",1)[0]
        self.assertIn("github.event_name == 'push'", policy)
        self.assertIn("inputs.manager_source_sha == github.sha", policy)
        self.assertIn("github.ref_protected && github.run_attempt == 1", policy)
        draft = workflow.split("  draft:\n",1)[1].split("  prepare:",1)[0]
        self.assertIn("inputs.product != 'manager' && github.event_name == 'pull_request'", draft)
        self.assertEqual(routing.select(self.records, "pull_request_target"), [])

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
        finalize = workflow.split("  finalize:\n", 1)[1].split("    runs-on:", 1)[0]
        self.assertIn("needs: [draft, prepare]", finalize)
        self.assertIn("inputs.product != 'manager'", finalize)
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

    def test_resume_is_bound_to_one_exact_merged_product_pr(self):
        repo_key = {"repo": {"full_name": "Bonzar/craft"}}
        pr = {
            "number": 570, "state": "closed", "merged": True, "merged_at": "2026-12-08",
            "user": {"login": "bonzar-craft-release[bot]"},
            "labels": [{"name": "autorelease: tagged"}],
            "base": {**repo_key, "ref": "main"},
            "head": {**repo_key, "ref": "release-please--branches--main--components--assertion-memory",
                     "sha": "a" * 40},
            "merge_commit_sha": "b" * 40, "title": "chore(main): release assertion-memory 9.2.0",
        }
        self.assertEqual(routing.resume_product_pr(pr, "570", self.records),
            {"pr": "570", "branch": pr["head"]["ref"], "source": "b"*40, "head": "a"*40})
        for change in ({"merged": False}, {"number": 571}, {"labels": []},
                       {"merge_commit_sha": "main"}, {"user": {"login": "owner"}},
                       {"head": {**pr["head"], "repo": {"full_name": "foreign/craft"}}},
                       {"head": {**pr["head"], "ref": "release-please--branches--main--components--craft-platform-manager"}}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                routing.resume_product_pr({**pr, **change}, "570", self.records)

    def test_product_chain_checks_only_required_successful_jobs_after_optional_skip(self):
        workflow = (repo / ".github/workflows/release-craft-service.yml").read_text()
        for job, required in {
            "prepare": ("draft",), "finalize": ("draft", "prepare"),
            "promote": ("draft", "prepare", "finalize"),
            "deliver_test_git": ("draft", "prepare", "promote"),
        }.items():
            block = workflow.split("  " + job + ":\n", 1)[1].split("    permissions:", 1)[0]
            self.assertIn("!cancelled()", block)
            for dependency in required:
                self.assertIn("needs." + dependency + ".result == 'success'", block)
        prepare = workflow.split("  prepare:\n", 1)[1].split("    permissions:", 1)[0]
        self.assertIn("outputs.created == 'true' && needs.draft.outputs.draft == 'true'", prepare)
        self.assertIn("require-draft.sh >/dev/null", workflow)
        delivery = workflow.split("  deliver_test_git:\n", 1)[1]
        self.assertIn("github.event.action == 'closed'", delivery)

    def test_old_paired_pr_has_no_release_job(self):
        self.assertEqual(routing.select(self.records, "pull_request",
                                        "release-please--branches--main", "Bonzar/craft"), [])


if __name__ == "__main__":
    unittest.main()
