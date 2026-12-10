from pathlib import Path
import json
import runpy
import subprocess
import unittest

HERE=Path(__file__).resolve().parent
V=runpy.run_path(str(HERE/"prepare-verified-manager-host-handoff.py"))
C=runpy.run_path(str(HERE/"test-manager-test-gate-capsule.py"))
A=V["AUTH"]

class Controller(unittest.TestCase):
    def setUp(self):
        c=C["CapsuleAuthority"]()
        c.setUp()
        self.addCleanup(c.doCleanups)
        c.make()
        self.case=c
        self.root=c.path.resolve()
        self.source,self.tag=C["SOURCE"],C["TAG"]
        receipt=c.receipt(c.cap)
        rb=json.dumps(receipt).encode()
        (self.root/A["RECEIPT"]).write_bytes(rb)
        a=c.assets(receipt,False)
        for entry in a:
            entry["size"]=(self.root/entry["name"]).stat().st_size
            if entry["name"]==A["RECEIPT"]:
                entry["digest"]="sha256:"+A["sha"](rb)
        self.release=c.release(a,False)
        self.calls=[]
        self.reject=False

    def call(self,argv):
        self.calls.append(argv)
        if argv==["api",f"repos/Bonzar/craft/releases/tags/{self.tag}"]:
            return json.dumps(self.release).encode()
        if argv==["api",f"repos/Bonzar/craft/git/ref/tags/{self.tag}"]:
            return json.dumps(dict(ref="refs/tags/"+self.tag,object=dict(type="commit",sha=self.source))).encode()
        assert argv[0:2]==["attestation","verify"]
        self.assertEqual(argv[3:],["--repo","Bonzar/craft","--signer-workflow",
             "Bonzar/craft/.github/workflows/release-craft-service.yml","--signer-digest",self.source,
             "--source-digest",self.source,"--source-ref","refs/heads/main","--deny-self-hosted-runners"])
        if self.reject: raise subprocess.CalledProcessError(1,argv)
        return b""

    def test_proof_requires_three_real_verifier_calls_and_exact_archive_recomputation(self):
        proof=V["prepare"](self.root,self.source,self.tag,23,call=self.call)
        self.assertEqual(proof["stage"],"test")
        self.assertEqual(proof["source_sha"],self.source)
        hashed={Path(args[2]).name for args in self.calls if args[:2]==["attestation","verify"]}
        self.assertEqual(hashed,{A["ARCHIVE"],A["ASSET"],A["RECEIPT"]})
        self.assertEqual(proof["capsule_manifest_sha256"],A["inspect"](self.case.cap,self.source)["manifest_sha256"])

    def test_live_controller_verification_only_after_existing_immutable_manager_seal(self):
        workflow=(HERE.parents[2]/".github/workflows/release-craft-service.yml").read_text()
        _,m=workflow.split("  finalize_manager_archive:",1)
        final,_=m.split("\n  promote:",1)
        key="prepare-verified-manager-host-handoff.py"
        self.assertEqual(workflow.count(key),1)
        self.assertLess(final.index("seal-manager-draft.sh"),final.index(key))
        self.assertIn("if: steps.manager_capsule.outputs.subject != ''",final)
        self.assertIn('"$DRAFT_RELEASE_ID"', final)
        self.assertIn("--check-only",final)
        self.assertNotIn("--apply-test-gate-capsule",final)
        self.assertNotIn("ssh",final)
        self.assertNotIn("docker load",final)

    def test_immutable_tag_alone_or_failed_postseal_never_authorizes_operator_handoff(self):
        r=dict(id=23,event="push",head_branch="main",head_sha=self.source,
               run_attempt=1,repository={"full_name":"Bonzar/craft"},head_repository={"full_name":"Bonzar/craft"},
               status="completed",conclusion="success")
        j=dict(id=45,head_sha=self.source,run_id=23,run_attempt=1,
               name="service (manager, craft-platform-manager, fixture) / finalize_manager_archive",
               status="completed",conclusion="success",
               steps=[dict(name=V["LIVE_CHECK"],status="completed",conclusion="success")])
        def substitute(run,job):
            def invoke(argv):
                self.assertEqual(argv[0],"api")
                return json.dumps({"workflow_runs":[run]} if "/runs?" in argv[1] else {"jobs":[job]}).encode()
            return invoke
        self.assertEqual(V["completed_publisher"](self.source,call=substitute(r,j)),
                         dict(run_id=23,job_id=45,run_attempt=1,source_sha=self.source,check=V["LIVE_CHECK"]))
        for changed_run, changed_job in (
            (r|{"status":"in_progress"},j),(r|{"run_attempt":2},j),
            (r|{"conclusion":"failure"},j),(r,j|{"steps":[]}),
            (r,j|{"steps":[dict(name=V["LIVE_CHECK"],status="completed",conclusion="failure")]}),
            (r,j|{"head_sha":"0"*40})):
            with self.subTest(run=changed_run,job=changed_job),self.assertRaises(ValueError):
                V["completed_publisher"](self.source,call=substitute(changed_run,changed_job))

    def test_no_handoff_when_verifier_rejects_or_release_is_mutable(self):
        self.reject=True
        with self.assertRaises(subprocess.CalledProcessError):
            V["prepare"](self.root,self.source,self.tag,23,call=self.call)
        self.calls.clear()
        self.release["immutable"]=False
        with self.assertRaises(ValueError):
            V["prepare"](self.root,self.source,self.tag,23,call=self.call)
        self.assertEqual(len(self.calls),1)


if __name__=="__main__":unittest.main()
