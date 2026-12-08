"""Select independently configured release services from the trusted base ref."""
import json
import os
from pathlib import Path
import re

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
        if event in {"pull_request", "pull_request_target"} and (repo != "Bonzar/craft" or head != branch):
            continue
        if event == "pull_request_target" and product != "manager":
            continue
        selected.append({"product": product, "component": component, "path": source})
    return selected


if __name__ == "__main__":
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
