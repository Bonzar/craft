"""Select independently configured release services from the trusted base ref."""
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path(".github/release-services")
MANAGER_SOURCE = "tools/assertion-memory-release/oci/coolify/bootstrap/manager"


def valid_profile(record):
    if record["product"] == "manager":
        return (record["component"] == "craft-platform-manager"
                and record["path"] == MANAGER_SOURCE
                and record["dockerfile"] == MANAGER_SOURCE + "/Dockerfile"
                and record["health"] == "manager-package"
                and record["rollout"] == [])
    return (record["component"] != "craft-platform-manager"
            and record["rollout"] == ["test", "prod"])



def select(records, event, head="", repo=""):
    if event not in {"push", "pull_request", "workflow_dispatch"}:
        return []
    selected = []
    seen_products = set()
    seen_components = set()
    for record in records:
        product, component, source = (record[key] for key in ("product", "component", "path"))
        if (not all(re.fullmatch(r"[a-z][a-z0-9-]{0,63}", value) for value in (product, component))
                or not re.fullmatch(r"[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_.-]+)*", source)
                or any(part in {".", ".."} for part in source.split("/"))
                or product in seen_products or component in seen_components
                or record["image"] != f"ghcr.io/bonzar/{component}"
                or not valid_profile(record)):
            raise ValueError("invalid or duplicate release service")
        seen_products.add(product)
        seen_components.add(component)
        branch = f"release-please--branches--main--components--{component}"
        if event == "pull_request" and (repo != "Bonzar/craft" or head != branch):
            continue
        selected.append({"product": product, "component": component, "path": source})
    return selected


def manager_release_head(associated_prs, source_sha):
    """Accept only the corresponding merged, release-bot manager PR."""
    if not re.fullmatch(r"[0-9a-f]{40}", source_sha) or not isinstance(associated_prs, list):
        raise ValueError("invalid merge provenance")
    matches = []
    for pr in associated_prs:
        head = pr.get("head") or {}
        base = pr.get("base") or {}
        if (pr.get("state") == "closed" and pr.get("merged_at")
                and pr.get("merge_commit_sha") == source_sha
                and (pr.get("user") or {}).get("login") == "bonzar-craft-release[bot]"
                and base.get("ref") == "main"
                and (base.get("repo") or {}).get("full_name") == "Bonzar/craft"
                and (head.get("repo") or {}).get("full_name") == "Bonzar/craft"
                and head.get("ref") == "release-please--branches--main--components--craft-platform-manager"
                and any(label.get("name") == "autorelease: pending" for label in pr.get("labels", []))
                and re.fullmatch(r"[0-9a-f]{40}", head.get("sha", ""))):
            matches.append(head["sha"])
    if len(matches) > 1:
        raise ValueError("ambiguous manager release provenance")
    return matches[0] if matches else ""


def resume_product_pr(pr, number, records, *, before_draft=False):
    """Take identity only from the exact merged release-bot PR in its expected stage."""
    expected_label = "autorelease: pending" if before_draft else "autorelease: tagged"
    if not re.fullmatch(r"[1-9][0-9]{0,8}", number) or not isinstance(pr, dict):
        raise ValueError("invalid requested product release PR")
    if (pr.get("number") != int(number) or pr.get("merged") is not True
            or pr.get("state") != "closed" or not pr.get("merged_at")
            or (pr.get("user") or {}).get("login") != "bonzar-craft-release[bot]"
            or not any(label.get("name") == expected_label for label in pr.get("labels", []))
            or (before_draft and any(label.get("name") == "autorelease: tagged" for label in pr.get("labels", [])))):
        raise ValueError("expected one merged release-bot PR in the required release stage")
    base, head = (pr.get("base") or {}), (pr.get("head") or {})
    branch, source, gate = head.get("ref"), pr.get("merge_commit_sha"), head.get("sha")
    repo = "Bonzar/craft"
    if (base.get("ref") != "main"
            or any((ref.get("repo") or {}).get("full_name") != repo for ref in (base, head))
            or not all(isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40}", sha)
                       for sha in (source, gate))):
        raise ValueError("unexpected product release provenance")
    selected = select(records, "pull_request", branch, repo)
    if len(selected) != 1 or selected[0]["product"] not in {"base", "visual"}:
        raise ValueError("resume requires one independent Base or Visual release")
    component = selected[0]["component"]
    if not re.fullmatch(r"chore\(main\): release " + re.escape(component) + r" [0-9]+\.[0-9]+\.[0-9]+",
                        pr.get("title", "")):
        raise ValueError("unexpected release proposal title")
    return {"pr": number, "branch": branch, "source": source, "head": gate}


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] in {"--resume-product", "--recover-product"}:
        records = json.loads((ROOT / "catalog.json").read_text())
        resolved = resume_product_pr(
            json.loads(Path(sys.argv[3]).read_text()), sys.argv[2], records,
            before_draft=sys.argv[1] == "--recover-product",
        )
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            for key, value in resolved.items():
                print(f"{key}={value}", file=output)
        raise SystemExit(0)
    if len(sys.argv) == 4 and sys.argv[1] == "--manager-push":
        source = sys.argv[2]
        head = manager_release_head(json.loads(Path(sys.argv[3]).read_text()), source)
        if head:
            with open(os.environ["GITHUB_OUTPUT"], "a") as output:
                print("head=" + head, file=output)
                print("source=" + source, file=output)
        raise SystemExit(0)
    records = json.loads((ROOT / "catalog.json").read_text())
    for definition in records:
        folder = ROOT / definition["product"]
        config = json.loads((folder / "release-please.json").read_text())
        manifest = json.loads((folder / "manifest.json").read_text())
        path = definition["path"]
        if (set(config["packages"]) != {path} or set(manifest) != {path}
                or not config["separate-pull-requests"]
                or config["packages"][path]["component"] != definition["component"]
                or not Path(definition["dockerfile"]).is_file()):
            raise SystemExit("Release metadata does not match service catalog")
    selected = select(records, os.environ["EVENT"], os.environ.get("RELEASE_HEAD", ""),
                      os.environ.get("RELEASE_HEAD_REPO", ""))
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        print("matrix=" + json.dumps(selected, separators=(",", ":")), file=output)
