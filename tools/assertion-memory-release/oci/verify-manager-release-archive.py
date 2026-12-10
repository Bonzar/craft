"""Verify the publication-only saved Docker/OCI image before it is signed."""
import hashlib
import json
from pathlib import Path
import re
import sys
import runpy
import tarfile

HEX = re.compile(r"[a-f0-9]{64}")
TAG = re.compile(r"craft-platform-manager-v(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)")


def require(ok):
    if not ok:
        raise ValueError("Manager archive does not match expected release")


def hashed(file):
    digest = hashlib.sha256()
    for chunk in iter(lambda: file.read(1 << 20), b""):
        digest.update(chunk)
    return digest.hexdigest()


def verify(archive, source, tag, payload, transfer, draft, capsule=None):
    require(re.fullmatch(r"[a-f0-9]{40}", source) and TAG.fullmatch(tag)
            and HEX.fullmatch(payload) and HEX.fullmatch(transfer)
            and re.fullmatch(r"[1-9][0-9]*", draft))
    archive = Path(archive)
    require(0 < archive.stat().st_size < 2 * 1024**3)
    with archive.open("rb") as f:
        require(hashed(f) == transfer)
    with tarfile.open(archive, "r:gz") as t:
        members = t.getmembers()
        require(len(members) <= 256 and len({m.name for m in members}) == len(members)
                and all(m.isdir() or m.isfile() for m in members))
        def metadata(name):
            m = t.getmember(name)
            require(m.isfile() and m.size <= (1 << 20))
            with t.extractfile(m) as f:
                return json.load(f)
        def verify_blob(descriptor):
            digest = descriptor["digest"]
            require(re.fullmatch(r"sha256:[a-f0-9]{64}", digest))
            name = "blobs/sha256/" + digest[7:]
            m = t.getmember(name)
            require(m.isfile() and m.size == descriptor["size"])
            with t.extractfile(m) as f:
                require(hashed(f) == digest[7:])
            return name
        descriptors = metadata("index.json")["manifests"]
        require(len(descriptors) == 1)
        descriptor = descriptors[0]
        # Docker save may omit the optional OCI descriptor platform. The hashed
        # image config must still declare linux/amd64; an explicit hint must agree.
        if "platform" in descriptor:
            require(descriptor["platform"] == {"os": "linux", "architecture": "amd64"})
        manifest = metadata(verify_blob(descriptor))
        config_name = verify_blob(manifest["config"])
        config = metadata(config_name)
        layers = [verify_blob(layer) for layer in manifest["layers"]]
        compat = metadata("manifest.json")
        image_tag = "craft-platform-manager:" + tag
        require(len(compat) == 1 and compat[0]["Config"] == config_name
                and compat[0]["Layers"] == layers and compat[0]["RepoTags"] == [image_tag])
        labels = config["config"]["Labels"]
        require(config["os"] == "linux" and config["architecture"] == "amd64"
                and config["config"]["Entrypoint"] == ["/usr/local/bin/craft-manager"]
                and labels["org.opencontainers.image.revision"] == source
                and labels["org.opencontainers.image.version"] == tag
                and labels["io.github.bonzar.craft.payload.sha256"] == payload)
    receipt = dict(schema_version=1, repo="Bonzar/craft", product="manager", draft_release_id=int(draft),
                source_sha=source, release_tag=tag, platform="linux/amd64", image_tag=image_tag,
                asset=archive.name, transfer_sha256=transfer, payload_sha256=payload,
                manifest_digest=descriptor["digest"], config_digest=manifest["config"]["digest"])
    if capsule is not None:
        authority = runpy.run_path(str(Path(__file__).with_name("coolify") / "bootstrap/manager/manager-test-gate-capsule.py"))
        receipt["gate_test_capsule"] = authority["inspect"](capsule, source)
    return receipt


if __name__ == "__main__":
    print(json.dumps(verify(*sys.argv[1:]), sort_keys=True))
