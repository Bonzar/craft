"""Pure pre-draft recovery guard; no GH calls and no side effects."""
from datetime import datetime
import re

REPO = "Bonzar/craft"
TOP = ".github/workflows/release-please.yml"
REUSABLE = "Bonzar/craft/.github/workflows/release-craft-service.yml"
GATE = "Require the successful product gate for the merged PR revision"
CREATOR = "Run googleapis/release-please-action@45996ed1f6d02564a971a2fa1b5860e934307cf7"
RESUME = "Reuse exactly the already verified product draft"


def verify_failed_closure(pr, run, jobs, *, number, run_id, source, head, product, component, source_path, published=False):
    """Prove the default product draft write never ran for this exact attempt."""
    if product not in {"base", "visual"} or not all(
        re.fullmatch(r"[0-9a-f]{40}", sha) for sha in (source, head)
    ):
        raise ValueError("invalid product or immutable pins")
    branch = "release-please--branches--main--components--" + component
    labels = frozenset(label["name"] for label in pr["labels"] if label["name"].startswith("autorelease: "))
    allowed_labels = {frozenset({"autorelease: pending"})}
    if published:
        allowed_labels |= {frozenset({"autorelease: tagged"}), frozenset({"autorelease: pending", "autorelease: tagged"})}
    if (
        pr["number"] != number or pr["state"] != "closed" or pr["merged"] is not True
        or pr["user"]["login"] != "bonzar-craft-release[bot]"
        or pr["base"]["ref"] != "main" or pr["base"]["repo"]["full_name"] != REPO
        or pr["head"]["ref"] != branch or pr["head"]["repo"]["full_name"] != REPO
        or pr["head"]["sha"] != head or pr["merge_commit_sha"] != source
        or not re.fullmatch(r"chore\(main\): release " + re.escape(component) + r" [0-9]+\.[0-9]+\.[0-9]+", pr["title"])
        or labels not in allowed_labels
    ):
        raise ValueError("not the exact still-pending reviewed merged product PR")
    if (
        run["id"] != run_id or run["event"] != "pull_request" or run["path"] != TOP
        or run["run_attempt"] != 1 or run["status"] != "completed" or run["conclusion"] != "failure"
        or run["repository"]["full_name"] != REPO or run["head_repository"]["full_name"] != REPO
        or run["head_sha"] != head or run["head_branch"] != branch
        or datetime.fromisoformat(run["run_started_at"].replace("Z", "+00:00"))
        < datetime.fromisoformat(pr["merged_at"].replace("Z", "+00:00"))
        or not any(x["sha"] == source and x["ref"] == "refs/heads/main" and x["path"] == f"{REUSABLE}@{source}"
                   for x in run["referenced_workflows"])
    ):
        raise ValueError("no positive exact merged-source provenance in failed closure run")
    if any(x["number"] != number for x in run["pull_requests"]):
        raise ValueError("contradictory pull request association")
    name = f"service ({product}, {component}, {source_path}) / draft"
    exact = [job for job in jobs if job["name"] == name]
    if len(exact) != 1 or exact[0]["status"] != "completed" or exact[0]["conclusion"] != "failure":
        raise ValueError("no exact failed draft job")
    steps = exact[0]["steps"]
    for target, want in ((GATE, "failure"), (CREATOR, "skipped"), (RESUME, "skipped")):
        if [item["conclusion"] for item in steps if item["name"] == target] != [want]:
            raise ValueError("cannot prove failure strictly before draft creation")
    return True


if __name__ == "__main__":
    import json
    from pathlib import Path
    import sys

    directory, pr, run, source, head, product, component, source_path, *mode = sys.argv[1:]
    if mode not in ([], ["--published"]):
        raise ValueError("invalid recovery mode")
    directory = Path(directory)

    def read(name):
        return json.loads((directory / (name + ".json")).read_text())

    verify_failed_closure(
        read("pr"), read("run"), [job for page in read("jobs") for job in page["jobs"]],
        number=int(pr), run_id=int(run), source=source, head=head, product=product,
        component=component, source_path=source_path, published=bool(mode),
    )
