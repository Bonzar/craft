"""Compare the read-only lane's actual guards with a reviewed main workflow."""
from itertools import product
from pathlib import Path
import re
import subprocess
import sys
from types import SimpleNamespace as NS
import yaml


def permitted(expression, github, inputs, variables):
    # Fixtures supply the only contexts and expression functions used here.
    python = re.sub(r"!(?!=)", " not ", expression.replace("&&", " and ").replace("||", " or "))
    return bool(eval("(" + python.strip() + ")", {"__builtins__": {}},
                     {"github": github, "inputs": inputs, "vars": variables,
                      "startsWith": lambda value, prefix: value.startswith(prefix)}))


def verify(main, branch):
    previous = main["jobs"]["configured"]
    jobs = branch["jobs"]
    configured = jobs["configured"]
    manual = jobs["direct_oidc_preflight"]
    assert {k:v for k,v in previous.items() if k!="if"} == {
        k:v for k,v in configured.items() if k!="if"}
    assert manual["environment"] == "configured-release-base-test"
    assert manual["permissions"] == {"contents":"read","id-token":"write"}
    steps = {s["name"]:s for s in manual["steps"] if "run" in s}
    classifier = steps["Classify direct GitHub OIDC claims without SSH"]
    ssh_check = steps["Verify Base TEST identity and known release without activation"]
    assert classifier["if"] == "inputs.tag == 'direct-oidc-profile'"
    assert ssh_check["if"] == "inputs.tag == 'direct-oidc-preflight'"
    assert "env" not in classifier
    assert "classify_oidc_profile.py" in classifier["run"]
    assert "direct_host" not in classifier["run"] and "secrets." not in classifier["run"]
    assert ssh_check["run"].endswith("docker-adapter/probe_oidc.py")
    for step in steps.values():
        subprocess.run(["bash", "-n"], input=step["run"], text=True, check=True)
    source = NS(name="fixture", full_name="Bonzar/craft")
    clean_run = dict(event="release", conclusion="success", run_attempt=1,
                     path=".github/workflows/assertion-memory-base.yml",
                     head_branch="assertion-memory-v9.1.32", head_repository=source)
    gh = dict(repository="Bonzar/craft", ref="refs/heads/main", ref_protected=True, run_attempt="1")
    checks = 0
    for tag, host, saved_host, protected, original, correct_repo in product(
            ("direct-oidc-profile", "direct-oidc-preflight", "direct-transport-preflight"),
            ("", "192.0.2.2"), ("", "example.invalid"), (True, False), ("1", "2"), (True, False)):
        inputs = NS(tag=tag, direct_host=host)
        variables = NS(PROJECT_RELEASE_BASE_ENTRY="true", PROJECT_RELEASE_AUTO="true",
                       BASE_TEST_DIRECT_HOST=saved_host)
        ctx = NS(**(gh | dict(event_name="workflow_dispatch", ref_protected=protected, run_attempt=original,
                              repository="Bonzar/craft" if correct_repo else "Other/craft")))
        assert not permitted(configured["if"], ctx, inputs, variables)
        expected = protected and original=="1" and correct_repo and (
            tag=="direct-oidc-profile" or (tag=="direct-oidc-preflight" and bool(host or saved_host)))
        assert permitted(manual["if"], ctx, inputs, variables) == expected
        checks += 1
    for enabled, protected, event, attempt, tag in product(
            ("true", "false"), (True, False), ("release", "push"), (1, 2),
            ("assertion-memory-v9.1.32", "assertion-memory-visual-v7.0.4")):
        run = NS(**(clean_run | dict(event=event,run_attempt=attempt,head_branch=tag)))
        ctx = NS(**(gh | dict(event_name="workflow_run", ref_protected=protected, event=NS(workflow_run=run))))
        variables = NS(PROJECT_RELEASE_BASE_ENTRY="true", PROJECT_RELEASE_AUTO=enabled)
        inputs = NS(tag="",direct_host="")
        before = permitted(previous["if"],ctx,inputs,variables)
        assert before == permitted(configured["if"],ctx,inputs,variables)
        assert not permitted(manual["if"],ctx,inputs,variables)
        checks += 1
    return checks


if __name__ == "__main__":
    main, branch = [yaml.safe_load(Path(path).read_text()) for path in sys.argv[1:]]
    print(f"PASS {verify(main, branch)} actual workflow guard cases")
