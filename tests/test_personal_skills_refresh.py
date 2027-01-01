import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "tools" / "personal-skills" / "refresh.py"


def digest(payload):
    return hashlib.sha256(payload).hexdigest()


def fingerprint(root):
    rows = []
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        rows.append(digest(path.read_bytes()) + "  " + path.relative_to(root).as_posix() + "\n")
    return digest("".join(sorted(rows, key=lambda s: s[66:])).encode())


class RefreshTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "source"
        self.repo.mkdir()
        self.git("init", "-q")
        self.reference = self.root / "approved"
        self.output = self.root / "bundle.zip"
        self.a = b"---\nname: left\n---\n# Left\n"
        self.b = b"---\nname: right\n---\n# Right\n"
        self.note = b"shared note\n"
        self.put("left/skill/SKILL.md", self.a)
        self.put("left/skill/references/a.md", b"v1\n")
        self.put("left/skill/note.md", self.note)
        self.put("right/skill/SKILL.md", self.b)
        self.put("left/module.toml", b'slug = "left"\n')
        self.put("right/module.toml", b'slug = "right"\nrequires = ["left"]\n')
        self.put("probe/skill/SKILL.md", b"not a managed package")
        self.put("left/skill/files", b"rules/extra.md\n")
        self.put("left/rules/extra.md", b"local only\n")
        for path, value in {
            "left/SKILL.md": self.a,
            "left/references/a.md": b"v1\n",
            "left/note.md": self.note,
            "left/extra.md": b"approved for Cloud\n",
            "right/SKILL.md": self.b + b"Approved note.\n",
            "right/left.md": self.a,
            "right/note.md": self.note,
            "right/references/a.md": b"v1\n",
            "right/extra.md": b"approved for Cloud\n",
        }.items():
            dst = self.reference / path
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(value)
        self.base = self.commit()
        self.tip = self.base
        self.approved = fingerprint(self.reference)

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-C", str(self.repo), "-c", "user.name=Fixture", "-c",
             "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false", *args]
        ).decode().strip()

    def put(self, path, content):
        dst = self.repo / "modules" / path
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(content)

    def commit(self):
        self.git("add", ".")
        self.git("commit", "-qm", "fixture")
        return self.git("rev-parse", "HEAD")

    def run_cli(self, *args, verify=False, ok=True, catalog=False, mismatch=False):
        cmd = [sys.executable, "-IB", str(CLI), str(self.repo), str(self.output),
               "--commit", self.tip, "--base", self.base, "--catalog" if catalog else "--reference",
               str(self.reference), "--reference-sha256", self.approved]
        if verify:
            cmd.append("--verify")
        proc = subprocess.run([*cmd, *args], capture_output=True, text=True, timeout=25)
        self.assertEqual(proc.returncode, 3 if mismatch else 0 if ok else 2, proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        if not ok:
            self.assertTrue(proc.stderr.startswith("refresh: "), proc.stderr)
        return proc.stdout + proc.stderr

    def test_baseline_includes_every_file_and_every_skill(self):
        self.run_cli()
        self.assertEqual(self.output.stat().st_mode & 0o077, 0)
        with zipfile.ZipFile(self.output) as package:
            manifest = json.loads(package.read("manifest.json"))
            self.assertEqual(manifest["source"]["commit"], self.base)
            self.assertEqual(manifest["source"]["tree"], self.git("rev-parse", "HEAD^{tree}"))
            self.assertEqual(manifest["sha256"], self.approved)
            self.assertEqual(manifest["changes"], {})
            self.assertEqual(len(manifest["files"]), 9)
            self.assertEqual(sorted(manifest["packages"]), ["left", "right"])
            self.assertEqual(len(package.namelist()), 12)
            for name in ("left", "right"):
                bundle = package.read("import/" + name + ".zip")
                self.assertEqual(digest(bundle), manifest["packages"][name])
                with zipfile.ZipFile(io.BytesIO(bundle)) as skill:
                    self.assertIn("SKILL.md", skill.namelist())
                    for item in skill.namelist():
                        key = name + "/" + item
                        self.assertEqual(skill.read(item), (self.reference / key).read_bytes())
                        self.assertEqual(skill.read(item), package.read("mirror/" + key))
        self.run_cli(verify=True)

    def test_update_shared_sources_in_all_copies_and_keep_cloud_only_content(self):
        self.put("left/skill/SKILL.md", self.a + b"New text.\n")
        self.put("left/skill/note.md", b"v2\n")
        self.put("left/skill/references/a.md", b"v2\n")
        self.tip = self.commit()
        self.run_cli()
        first = self.output.read_bytes()
        with zipfile.ZipFile(self.output) as pkg:
            self.assertEqual(pkg.read("mirror/left/SKILL.md"), self.a + b"New text.\n")
            self.assertEqual(pkg.read("mirror/right/left.md"), self.a + b"New text.\n")
            self.assertEqual(pkg.read("mirror/left/references/a.md"), b"v2\n")
            self.assertEqual(pkg.read("mirror/right/SKILL.md"), self.b + b"Approved note.\n")
            self.assertEqual(pkg.read("mirror/left/extra.md"), b"approved for Cloud\n")
            for name in ("left", "right"):
                self.assertEqual(pkg.read("mirror/" + name + "/note.md"), b"v2\n")
            changes = json.loads(pkg.read("manifest.json"))["changes"]
            self.assertEqual(len(changes), 6)
            self.assertEqual(changes["right/note.md"], {"from": digest(self.note), "to": digest(b"v2\n")})
            self.assertEqual(changes["left/SKILL.md"], changes["right/left.md"])
        self.output = self.root / "another.zip"
        self.run_cli()
        self.assertEqual(first, self.output.read_bytes())

    def test_audit_reports_ranges_without_printing_contents_or_editing_the_zip(self):
        self.put("left/skill/note.md", b"v2\n")
        self.tip = self.commit()
        self.run_cli()
        first = self.output.read_bytes()
        visible = self.root / "visible"
        for path in self.reference.rglob("*.md"):
            dest = visible / path.relative_to(self.reference)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(path.read_bytes())
        (visible / "right/extra.md").unlink()
        (visible / "left/extra.md").write_bytes(b"LOCAL-ONLY-VALUE")
        (visible / "left/other.md").write_bytes(b"unconfirmed")
        output = self.run_cli("--audit", str(visible), verify=True, mismatch=True)
        self.assertNotIn("LOCAL-ONLY-VALUE", output)
        report = json.loads(output)
        self.assertEqual(report["source"]["commit"], self.tip)
        self.assertEqual(report["reference"]["commit"], self.base)
        audit = report["audit"]
        self.assertEqual(audit["matched"], 5)
        self.assertEqual(audit["missing"], ["right/extra.md"])
        self.assertEqual(audit["extra"], ["left/other.md"])
        self.assertEqual(len(audit["different"]), 3)
        self.assertEqual(audit["different"]["left/note.md"],
                         {"observed": digest(self.note), "expected": digest(b"v2\n")})
        self.assertEqual(first, self.output.read_bytes())

    def test_audit_only_accepts_a_complete_match_and_requires_verify(self):
        self.run_cli("--audit", str(self.reference), ok=False)
        self.assertFalse(self.output.exists())
        self.run_cli()
        result = json.loads(self.run_cli("--audit", str(self.reference), verify=True))
        self.assertEqual(result["audit"],
                         {"matched": 9, "different": {}, "missing": [], "extra": []})
        self.output.write_bytes(b"wrong transport")
        self.run_cli("--audit", str(self.reference), verify=True, ok=False)

    def test_read_only_catalog_can_recover_a_known_release(self):
        self.put("vm-changes/module.toml", b'slug = "vm-changes"\n')
        text = b"---\nname: vm-changes\n---\n# Instructions\n"
        self.put("vm-changes/skill/SKILL.md", text)
        self.put("vm-changes/skill/admission.mjs", b"// known attachment\n")
        self.base = self.tip = self.commit()
        folder = self.reference / "vm-changes"
        folder.mkdir()
        (folder / "SKILL.md").write_bytes(text)
        (folder / "admission.mjs").write_bytes(b"// known attachment\n")
        self.approved = fingerprint(self.reference)
        self.run_cli()
        (folder / "SKILL.md").write_bytes(text + b"older snapshot\n")
        (folder / "admission.mjs").unlink()
        self.run_cli(verify=True, catalog=True)
        (self.reference / "right/SKILL.md").write_bytes(b"wrong Cloud text\n")
        self.run_cli(verify=True, catalog=True, ok=False)

    def test_catalog_preserves_cloud_header_and_uses_only_the_approved_task_body(self):
        text = b"---\nname: craft-task\n---"
        current = b"\n\n# Heading\nNew guidance\n"
        old = b"\n\n# Heading\nOld guidance\n"
        key = "craft-task"
        self.put(key + "/module.toml", b'slug = "craft-task"\n')
        self.put(key + "/skill/SKILL.md", text + current)
        self.put("craft-project-review/module.toml",
                 b'slug = "craft-project-review"\nrequires = ["craft-task"]\n')
        rev = b"---\nname: craft-project-review\n---\n# Review\n"
        self.put("craft-project-review/skill/SKILL.md", rev)
        self.base = self.tip = self.commit()
        task = self.reference / key
        review = self.reference / "craft-project-review"
        task.mkdir()
        review.mkdir()
        header = text + b"\n## Cloud\nApproved restrictions"
        (task / "SKILL.md").write_bytes(header + current)
        (review / "SKILL.md").write_bytes(rev)
        (review / "craft-task.md").write_bytes(text + current)
        self.approved = fingerprint(self.reference)
        self.run_cli()
        (task / "SKILL.md").write_bytes(header + old)
        self.run_cli(verify=True, catalog=True)
        (review / "craft-task.md").write_bytes(text + old)
        self.run_cli(verify=True, catalog=True, ok=False)

    def test_catalog_is_not_a_way_to_ignore_missing_markdown(self):
        (self.reference / "right/left.md").unlink()
        self.run_cli(ok=False, catalog=True)
        self.assertFalse(self.output.exists())

    def test_catalog_refuses_changes_to_an_approved_script(self):
        self.put("vm-changes/module.toml", b'slug = "vm-changes"\n')
        text = b"---\nname: vm-changes\n---\n# Rules\n"
        self.put("vm-changes/skill/SKILL.md", text)
        self.put("vm-changes/skill/admission.mjs", b"// original")
        self.base = self.commit()
        folder = self.reference / "vm-changes"
        folder.mkdir()
        (folder / "SKILL.md").write_bytes(text)
        (folder / "admission.mjs").write_bytes(b"// original")
        self.approved = fingerprint(self.reference)
        (folder / "admission.mjs").unlink()
        self.put("vm-changes/skill/admission.mjs", b"// replacement")
        self.tip = self.commit()
        self.assertIn("script", self.run_cli(catalog=True, ok=False))

    def test_dependency_copies_cannot_be_skipped_even_with_matching_local_sum(self):
        (self.reference / "right/left.md").unlink()
        self.approved = fingerprint(self.reference)
        self.run_cli(ok=False)

    def test_reference_does_not_authorize_an_unrelated_module_file(self):
        extra = self.reference / "left/right.md"
        extra.write_bytes(self.b)
        self.approved = fingerprint(self.reference)
        self.run_cli(ok=False)

    def test_cycle_in_source_graph_is_rejected(self):
        self.put("left/module.toml", b'slug = "left"\nrequires = ["right"]\n')
        self.base = self.tip = self.commit()
        self.assertIn("cycle", self.run_cli(ok=False))

    def test_mismatched_slug_is_rejected(self):
        self.put("left/module.toml", b'slug = "different"\n')
        self.base = self.tip = self.commit()
        self.run_cli(ok=False)

    def test_unreviewed_script_is_not_forwarded(self):
        self.put("right/skill/other.mjs", b"// unrelated\n")
        (self.reference / "right/other.mjs").write_bytes(b"// unrelated\n")
        self.base = self.tip = self.commit()
        self.approved = fingerprint(self.reference)
        self.run_cli(ok=False)

    def test_duplicate_attachment_is_rejected(self):
        self.put("right/skill/left.md", self.a)
        self.base = self.tip = self.commit()
        self.assertIn("collision", self.run_cli(ok=False))

    def test_source_mismatch_cannot_be_treated_as_a_cloud_override(self):
        self.put("agent-system/module.toml", b'slug = "agent-system"\n')
        current = b"---\nname: agent-system\n---\n# Policy\n"
        self.put("agent-system/skill/SKILL.md", current)
        self.base = self.tip = self.commit()
        folder = self.reference / "agent-system"
        folder.mkdir()
        (folder / "SKILL.md").write_bytes(current + b"unrelated instructions\n")
        self.approved = fingerprint(self.reference)
        self.run_cli(ok=False)
        self.assertFalse(self.output.exists())

    def test_new_local_link_must_resolve_in_each_copy(self):
        self.put("left/skill/SKILL.md", self.a + b"[read](./references/a.md#anchor)\n")
        self.tip = self.commit()
        self.run_cli()
        self.output = self.root / "missing.zip"
        self.put("left/skill/SKILL.md", self.a + b"[read](./missing.md)\n")
        self.tip = self.commit()
        self.assertIn("left/SKILL.md", self.run_cli(ok=False))
        self.assertFalse(self.output.exists())

    def test_reference_links_are_checked_in_the_nested_skill_and_its_consumer(self):
        text = self.a + b"\n[Read][steps]\n\n[steps]: refs/gone.md\n"
        self.put("left/skill/SKILL.md", text)
        self.tip = self.commit()
        self.assertIn("broken package link", self.run_cli(ok=False))
        self.assertFalse(self.output.exists())
        self.put("left/skill/SKILL.md",
                 self.a + b"\n[Read][steps]\n\n[steps]: <references/a.md#here> 'Title'\n")
        self.tip = self.commit()
        self.run_cli()
        self.run_cli(verify=True)
        with zipfile.ZipFile(self.output) as z:
            for folder in ("left", "right"):
                self.assertEqual(z.read("mirror/" + folder + "/references/a.md"), b"v1\n")

    def test_copied_instruction_cannot_reference_a_file_present_only_in_the_consumer(self):
        self.put("right/skill/guide.md", b"guide\n")
        (self.reference / "right/guide.md").write_bytes(b"guide\n")
        self.approved = fingerprint(self.reference)
        self.base = self.commit()
        self.put("left/skill/SKILL.md", self.a + b"\n[Guide][]\n\n[guide]: guide.md\n")
        self.tip = self.commit()
        self.assertIn("left/SKILL.md", self.run_cli(ok=False))
        self.assertFalse(self.output.exists())

    def test_reference_in_a_single_cloud_copy_is_verified_in_its_own_package(self):
        (self.reference / "right/extra.md").write_bytes(b"[Self]\n\n[Self]: absent.md\n")
        self.approved = fingerprint(self.reference)
        self.assertIn("right/extra.md", self.run_cli(ok=False))
        self.assertFalse(self.output.exists())

    def test_markdown_examples_are_not_live_links(self):
        text = (b"\n`[example](gone.md)`\n\n~~~md\n[other](missing.md)\n~~~\n"
                b"\n[Guide][read]\n\n[read]:\n  references/a.md\n")
        self.put("left/skill/SKILL.md", self.a + text)
        self.tip = self.commit()
        self.run_cli()
        self.run_cli(verify=True)

    def test_encoded_missing_images_and_html_references_are_checked(self):
        for content in (b"![missing][ref]\n\n[ref]: absent.md", b"[link](../left/note.md)",
                        b"[link](%2e%2e/left/note.md)", b"[file](//host/path)",
                        b'<a href="absent.md">Read</a>', b'<img src="absent.png">'):
            with self.subTest(content=content):
                self.put("left/skill/SKILL.md", self.a + b"\n" + content + b"\n")
                self.tip = self.commit()
                self.assertIn("left/SKILL.md", self.run_cli(ok=False))
                self.assertFalse(self.output.exists())

    def test_unavailable_markdown_parser_refuses_build(self):
        import shutil
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        (bin_dir / "git").symlink_to(shutil.which("git"))
        env = os.environ.copy()
        env["PATH"] = str(bin_dir)
        result = subprocess.run([sys.executable, "-IB", str(CLI), str(self.repo), str(self.output),
                                 "--commit", self.tip, "--base", self.base,
                                 "--reference", str(self.reference), "--reference-sha256", self.approved],
                                env=env, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 2)
        self.assertIn("Pandoc", result.stderr)
        self.assertFalse(self.output.exists())

    def test_machine_specific_and_private_links_need_review(self):
        for link in ("[open](file:///tmp/example.md)", "[local](data:text/plain,sample)",
                     "block://" + "12345678-" + "1111-" * 3 + "123456789abc"):
            with self.subTest(link=link):
                self.put("left/skill/SKILL.md", self.a + link.encode())
                self.tip = self.commit()
                self.assertIn("left/SKILL.md", self.run_cli(ok=False))
                self.assertFalse(self.output.exists())

    def test_unresolved_build_parameters_are_not_shipped(self):
        self.put("left/skill/SKILL.md", self.a + b"{{HARNESS_SETTINGS}}\n")
        self.tip = self.commit()
        self.run_cli(ok=False)
        self.assertFalse(self.output.exists())

    def test_siblings_are_not_in_the_same_archive(self):
        self.put("left/skill/SKILL.md", self.a + b"[other](../right/SKILL.md)\n")
        self.tip = self.commit()
        self.run_cli(ok=False)
        self.assertFalse(self.output.exists())

    def test_transformed_source_changes_require_review(self):
        self.put("right/skill/SKILL.md", self.b + b"LOCAL-ONLY-VALUE\n")
        self.tip = self.commit()
        error = self.run_cli(ok=False)
        self.assertIn("right/SKILL.md", error)
        self.assertNotIn("LOCAL-ONLY-VALUE", error)
        self.assertFalse(self.output.exists())

    def test_changed_catalog_or_resource_stops_build(self):
        self.put("new/skill/SKILL.md", b"new package")
        self.tip = self.commit()
        self.run_cli(ok=False)
        self.assertFalse(self.output.exists())

    def test_undeclared_addition_and_removed_source_stop_build(self):
        self.put("left/skill/other.md", b"unreviewed")
        self.tip = self.commit()
        self.run_cli(ok=False)
        (self.repo / "modules/left/skill/other.md").unlink()
        (self.repo / "modules/left/skill/note.md").unlink()
        self.tip = self.commit()
        self.run_cli(ok=False)
        self.assertFalse(self.output.exists())

    def test_untrusted_reference_never_supplies_content(self):
        (self.reference / "left/extra.md").write_bytes(b"unapproved\n")
        self.run_cli(ok=False)
        self.assertFalse(self.output.exists())

    def test_incomplete_reference_is_rejected_even_with_matching_local_sum(self):
        (self.reference / "left/references/a.md").unlink()
        self.approved = fingerprint(self.reference)
        self.run_cli(ok=False)
        self.assertFalse(self.output.exists())

    def test_dirty_and_wrong_commits_do_not_create_output(self):
        self.put("left/skill/SKILL.md", self.a + b"local edit\n")
        self.run_cli(ok=False)
        self.commit()
        self.run_cli(ok=False)
        self.assertFalse(self.output.exists())

    def test_invalid_source_or_reference_links_are_rejected(self):
        src = self.repo / "modules/left/skill/note.md"
        src.unlink()
        src.symlink_to("SKILL.md")
        self.tip = self.commit()
        self.run_cli(ok=False)
        self.assertFalse(self.output.exists())

    def test_reference_must_be_regular_files_even_when_bytes_match(self):
        src = self.reference / "right/note.md"
        src.unlink()
        src.symlink_to("../left/note.md")
        self.run_cli(ok=False)
        self.assertFalse(self.output.exists())

    def test_existing_output_and_altered_package_are_not_overwritten(self):
        self.run_cli()
        first = self.output.read_bytes()
        self.run_cli(ok=False)
        self.assertEqual(first, self.output.read_bytes())
        with zipfile.ZipFile(self.output, "a") as pkg:
            pkg.writestr("../extra.md", b"unexpected")
        changed = self.output.read_bytes()
        self.run_cli(verify=True, ok=False)
        self.assertEqual(changed, self.output.read_bytes())

    def test_output_cannot_land_in_the_repository_or_reference(self):
        for parent in (self.repo, self.reference):
            self.output = parent / "unsafe.zip"
            self.run_cli(ok=False)
            self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
