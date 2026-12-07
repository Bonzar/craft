"""Inert automatic release contract fixture. No GitHub or Portainer clients."""
import unittest

REPO = "Bonzar/craft"
UPSTREAM = ".github/workflows/assertion-memory-base.yml"
MAIN = "refs/heads/main"
ENV = "configured-release-base-test"
CALLER = REPO + "/.github/workflows/configured-base-release.yml@" + MAIN
REUSABLE = REPO + "/.github/workflows/configured-release-reusable.yml@"


def authorize(event, signed_claims, receipt, trusted):
    """Claims must already be independently signature/issuer/audience verified."""
    run = event["workflow_run"]
    if (event["event_name"] != "workflow_run" or event["ref"] != MAIN
            or event["protected"] is not True
            or run != dict(id=receipt["build_run_id"], path=UPSTREAM, event="release",
                           conclusion="success", run_attempt=1, repository=REPO,
                           head_sha=receipt["release_source"], head_branch=receipt["tag"])):
        raise ValueError("unexpected_upstream")
    expected = dict(repository=REPO, repository_id="1260097465", ref=MAIN,
                    environment=ENV, event_name="workflow_run", run_attempt="1",
                    workflow_ref=CALLER, workflow_sha=trusted["controller_sha"],
                    job_workflow_ref=REUSABLE + trusted["reusable_sha"],
                    job_workflow_sha=trusted["reusable_sha"], aud=receipt["audience"])
    if any(signed_claims.get(k) != v for k, v in expected.items()):
        raise ValueError("unexpected_automatic_identity")
    if receipt.get("product") != "base" or receipt.get("attested") is not True:
        raise ValueError("unverified_artifact")
    return "synthetic_automatic_contract_verified"


class AutomaticContractTest(unittest.TestCase):
    def test_exact_release_run_and_reusable_claims(self):
        trust = {"controller_sha": "a"*40, "reusable_sha": "b"*40}
        receipt = dict(build_run_id=17, release_source="c"*40, tag="assertion-memory-v9.1.32",
                       audience="synthetic_digest_bound_audience", product="base", attested=True)
        run = dict(id=17, path=UPSTREAM, event="release", conclusion="success",
                   run_attempt=1, repository=REPO, head_sha="c"*40, head_branch=receipt["tag"])
        event = dict(event_name="workflow_run", ref=MAIN, protected=True, workflow_run=run)
        claims = dict(repository=REPO, repository_id="1260097465", ref=MAIN,
                      environment=ENV, event_name="workflow_run", run_attempt="1",
                      workflow_ref=CALLER, workflow_sha="a"*40,
                      job_workflow_ref=REUSABLE+"b"*40, job_workflow_sha="b"*40,
                      aud=receipt["audience"])
        self.assertEqual(authorize(event, claims, receipt, trust), "synthetic_automatic_contract_verified")
        for key, value in (("job_workflow_ref", None), ("job_workflow_sha", None),
                           ("event_name", "workflow_dispatch"), ("environment", "prod"),
                           ("aud", "wrong")):
            with self.assertRaises(ValueError):
                authorize(event, claims | {key:value}, receipt, trust)
        with self.assertRaises(ValueError):
            authorize(event | {"workflow_run":run | {"id":18}}, claims, receipt, trust)
        with self.assertRaises(ValueError):
            authorize(event, claims, receipt | {"attested":False}, trust)


if __name__ == "__main__":
    unittest.main()
