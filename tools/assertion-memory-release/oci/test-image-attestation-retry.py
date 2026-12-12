from pathlib import Path
import runpy
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
M = runpy.run_path(str(HERE / "image-attestation-retry.py"))
Stop, decide, finish, parse_http = (M[k] for k in ("Stop", "decide", "finish", "parse_http"))


class Retry(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.sha = "a" * 40
        self.digest = "sha256:" + "b" * 64
        self.env = dict(PRODUCT="base", IMAGE="ghcr.io/bonzar/assertion-memory@"+self.digest,
                        IMAGE_DIGEST=self.digest, GITHUB_REPOSITORY="Bonzar/craft",
                        GITHUB_REF="refs/heads/main", GITHUB_REF_PROTECTED="true",
                        GITHUB_RUN_ATTEMPT="1", GITHUB_EVENT_NAME="pull_request",
                        GITHUB_SHA=self.sha, SOURCE_SHA=self.sha, RUNNER_TEMP=str(self.root),
                        FIRST_OUTCOME="failure", PUBLISH_BUDGET_START="100", FIRST_BUNDLE=str(self.root/"new-bundle.jsonl"))
        self.ref = dict(ref="refs/heads/main", object=dict(type="commit", sha=self.sha))

    def attempt(self, *replies, env=None, verifier=None, monotonic=lambda: 100):
        self.paths, self.sleep, self.verify = [], [], []
        records = iter(replies)
        def read(path):
            self.paths.append(path)
            value = next(records)
            if isinstance(value, Exception):
                raise value
            return value
        def verified(*args, **kw):
            self.verify.append((args,kw))
            return verifier(*args, **kw) if verifier is not None else True
        return decide(self.env | (env or {}), reader=read, verifier=verified, sleep=self.sleep.append, monotonic=monotonic)

    def test_absence_confirmed_one_retry_can_recover_without_repush(self):
        none = {"attestations":[]}
        self.assertEqual(self.attempt(self.ref,none,none,none,self.ref),"true")
        self.assertEqual(self.paths, ["git/ref/heads/main"]+
                         [f"attestations/{self.digest}?per_page=100"]*3+["git/ref/heads/main"])
        self.assertEqual(self.sleep,[2,5])
        self.assertFalse(self.verify)
        bundle=self.root/"successful-retry.jsonl"
        bundle.write_text("fixture bundle")
        value="https://github.com/Bonzar/craft/attestations/12345"
        env=self.env | dict(RETRY_OUTCOME="success", RETRY_ID="12345", RETRY_URL=value,
                           RETRY_BUNDLE=str(bundle))
        checked=[]
        self.assertEqual(finish(env, verifier=lambda *x,**kw: checked.append((x,kw)) or True, reader=lambda _:self.ref), value)
        self.assertEqual(checked,[((self.env["IMAGE"],self.sha,bundle.resolve()), {"source":self.sha})])

    def test_existing_publish_time_or_slow_readback_can_exhaust_retry_budget(self):
        empty = {"attestations": []}
        with self.assertRaisesRegex(Stop, "insufficient_retry_budget"):
            self.attempt(monotonic=lambda: 641)
        self.assertEqual(self.paths, [])
        stamps = iter([630, 641])
        with self.assertRaisesRegex(Stop, "insufficient_retry_budget"):
            self.attempt(self.ref, empty, empty, empty, self.ref, monotonic=stamps.__next__)
        self.assertEqual(len(self.paths), 5)
        with self.assertRaisesRegex(Stop, "missing_retry_budget"):
            self.attempt(env={"PUBLISH_BUDGET_START": ""})
        self.assertEqual(self.attempt(self.ref, empty, empty, empty, self.ref,
                                      monotonic=lambda: 640), "true")

    def test_live_github_deprecation_notice_is_not_pagination(self):
        notice = ('<https://docs.github.com/en/rest/about-the-rest-api/api-versions>; '
                  'rel="deprecation"; type="text/html"')
        def response(header):
            return 'HTTP/2 200\r\n' + header + '\r\n\r\n{"attestations":[]}'
        self.assertEqual(parse_http(response('link: ' + notice)), {"attestations": []})
        for suffix in (', <another-page>; rel="next"', '\r\nLink: <another-page>; rel="next"',
                       '\r\n <another-page>; rel="next"', '\r\nLink: ' + notice):
            with self.subTest(suffix=suffix), self.assertRaisesRegex(Stop, "ambiguous_pagination"):
                parse_http(response("Link: " + notice + suffix))

    def test_published_or_partial_signature_is_not_a_retry_or_a_receipt(self):
        none={"attestations":[]}
        item={"attestations":[{"repository_id":1,"bundle_url":"redacted"}]}
        with self.assertRaisesRegex(Stop,"prior_matching_signature_present"):
            self.attempt(self.ref,none,item)
        self.assertEqual(self.verify,[((self.env["IMAGE"],self.sha), {"source":self.sha})])
        with self.assertRaisesRegex(Stop,"present_but_unverifiable_signature"):
            self.attempt(self.ref,item,verifier=lambda *x,**kw: False)
        for kinds in ({"FIRST_ID":"12345"}, {"FIRST_URL":"https://github.com/Bonzar/craft/attestations/12345"}):
            with self.subTest(kinds=kinds), self.assertRaisesRegex(Stop,"partial_action_result_not_confirmed"):
                self.attempt(self.ref,none,env=kinds)
        Path(self.env["FIRST_BUNDLE"]).write_text("partial")
        with self.assertRaisesRegex(Stop,"partial_action_result_not_confirmed"):
            self.attempt(self.ref,none)
        with self.assertRaisesRegex(Stop,"attestation_retry_exhausted"):
            finish(self.env | {"RETRY_OUTCOME":"skipped"},verifier=lambda *x: True)

    def test_auth_malformed_or_inconclusive_readbacks_deny_retry(self):
        for status,error in ((401,"readback_denied"),(403,"readback_denied"),(404,"unconfirmed_readback"),
                             (429,"unconfirmed_readback"),(500,"unconfirmed_readback")):
            with self.subTest(status=status), self.assertRaisesRegex(Stop,error):
                parse_http(f"HTTP/2.0 {status} response\r\n\r\n{{}}")
        with self.assertRaisesRegex(Stop,"ambiguous_readback"):
            parse_http('HTTP/2.0 200 OK\r\n\r\n{"attestations":[{}],"attestations":[]}')
        with self.assertRaisesRegex(Stop,"ambiguous_pagination"):
            parse_http('HTTP/2.0 200 OK\r\nLink: <some-detail>; rel="next"\r\n\r\n{"attestations":[]}')
        self.assertEqual(parse_http('HTTP/2.0 200 OK\r\nContent-Type: application/json\r\n\r\n{"attestations":[]}'),
                         {"attestations":[]})
        with self.assertRaisesRegex(Stop,"unreadable_readback"):
            self.attempt(self.ref,{"attestations":None})

    def test_stale_wrong_scope_and_workflow_retry_are_denied(self):
        moved = self.ref | {"object":{"type":"commit","sha":"c"*40}}
        with self.assertRaisesRegex(Stop,"stale_protected_main"):
            self.attempt(moved)
        with self.assertRaisesRegex(Stop,"stale_protected_main"):
            self.attempt(self.ref,*[{"attestations":[]}]*3,moved)
        with self.assertRaisesRegex(Stop,"stale_protected_main"):
            finish(self.env | {"RETRY_OUTCOME":"success"},reader=lambda _:moved)
        for env in ({"GITHUB_RUN_ATTEMPT":"2"},{"GITHUB_REF_PROTECTED":"false"},
                    {"GITHUB_REPOSITORY":"wrong/project"},{"GITHUB_REF":"refs/heads/other"}):
            with self.subTest(env=env), self.assertRaisesRegex(Stop,"unexpected_workflow_binding"):
                self.attempt(env=env)
        with self.assertRaisesRegex(Stop,"unexpected_image_binding"):
            self.attempt(env={"IMAGE":"ghcr.io/bonzar/assertion-memory:latest"})
        with self.assertRaisesRegex(Stop,"nonordinary_release_ref"):
            self.attempt(env={"GITHUB_EVENT_NAME":"workflow_dispatch"})

    def test_no_unverified_url_when_retry_failed_or_bundle_bad(self):
        for status in ("failure","skipped","cancelled",""):
            with self.subTest(status=status), self.assertRaisesRegex(Stop,"attestation_retry_exhausted"):
                finish(self.env | {"RETRY_OUTCOME":status})
        bundle=self.root/"retry.jsonl"
        bundle.write_text("fixture")
        env=self.env | dict(RETRY_OUTCOME="success", RETRY_ID="12345",
                            RETRY_URL="https://github.com/Bonzar/craft/attestations/12345", RETRY_BUNDLE=str(bundle))
        self.assertTrue(finish(env, reader=lambda _: self.ref, verifier=lambda *x, **kw: True).endswith("/12345"))
        with self.assertRaisesRegex(Stop,"action_bundle_not_verified"):
            finish(env, reader=lambda _: self.ref, verifier=lambda *x, **kw: False)
        for bad in ({"RETRY_URL":"https://evil.invalid/"},{"RETRY_URL":env["RETRY_URL"]+"?a"},
                    {"RETRY_ID":""},{"RETRY_BUNDLE":str(self.root/"absent.jsonl")}):
            with self.subTest(bad=bad), self.assertRaisesRegex(Stop,"missing_successful_action_receipt"):
                finish(env|bad,reader=lambda _: self.ref,verifier=lambda *x, **kw: True)

    def test_stock_success_uses_original_url_with_no_new_network_or_retry_requirements(self):
        def forbidden(*args, **kwargs):
            self.fail("normal signing success must not use retry readback, verification, or clock")
        url = "https://github.com/Bonzar/craft/attestations/12345"
        env = dict(FIRST_OUTCOME="success", FIRST_URL=url, RETRY_OUTCOME="skipped")
        self.assertEqual(decide(env, reader=forbidden, verifier=forbidden,
                                sleep=forbidden, monotonic=forbidden), "false")
        self.assertEqual(finish(env, reader=forbidden, verifier=forbidden), url)
        with self.assertRaisesRegex(Stop,"unexpected_extra_signing_action"):
            finish(env|{"RETRY_OUTCOME":"success"}, reader=forbidden, verifier=forbidden)
        for invalid in ("", url+"\nextra=value", url+"\rextra=value"):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(Stop,"missing_successful_action_receipt"):
                finish(env|{"FIRST_URL":invalid}, reader=forbidden, verifier=forbidden)

    def test_protected_graph_uses_same_unchanged_pinned_action_and_immutable_subject(self):
        root=HERE.parents[2]
        workflow=(root/".github/workflows/prepare-craft-release-image.yml").read_text()
        work=workflow.split("  publish:\n",1)[1]
        self.assertIn("github.run_attempt == 1",work)
        self.assertEqual(work.count("docker push "),1)
        self.assertEqual(work.count("actions/attest@1e69f48acb82d1966a394da916b4c1698aa569d6"),2)
        self.assertEqual(work.count("subject-name: ${{ steps.publish.outputs.image_name }}"),2)
        self.assertEqual(work.count("subject-digest: ${{ steps.publish.outputs.image_digest }}"),2)
        self.assertEqual(work.count("push-to-registry: false"),2)
        self.assertEqual(work.count("continue-on-error: true"),1)
        self.assertIn("if: steps.retry_attestation.outputs.retry == 'true'",work)
        self.assertIn("attestation_url: ${{ steps.resolve_attestation.outputs.attestation_url }}",work)
        self.assertIn("inputs.product != 'manager'",work)
        self.assertNotIn("attestation_url: ${{ steps.attest.outputs.attestation-url }}",work)


if __name__=="__main__":
    unittest.main()
