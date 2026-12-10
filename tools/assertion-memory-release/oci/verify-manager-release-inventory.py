"""Check the signed Manager archive/receipt inventory without touching the host."""
import hashlib
import json
from pathlib import Path
import re
import sys

ARCHIVE = "craft-platform-manager-linux-amd64.tar.gz"
RECEIPT = "craft-oci-receipt.json"
FIELDS = {
    "schema_version", "repo", "product", "draft_release_id", "source_sha", "release_tag",
    "platform", "image_tag", "asset", "transfer_sha256", "payload_sha256", "manifest_digest",
    "config_digest",
}


def require(condition):
    if not condition:
        raise ValueError("Invalid immutable Manager release inventory")


def unique(pairs):
    obj = {}
    for key, value in pairs:
        require(key not in obj)
        obj[key] = value
    return obj


def document(path):
    require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= 1 << 20)
    data = path.read_bytes()
    record = json.loads(data, object_pairs_hook=unique)
    require(isinstance(record, dict))
    return data, record


def check_receipt(receipt):
    require(set(receipt) == FIELDS and type(receipt["schema_version"]) is int
            and receipt["schema_version"] == 1
            and receipt["repo"] == "Bonzar/craft" and receipt["product"] == "manager"
            and type(receipt["draft_release_id"]) is int and receipt["draft_release_id"] > 0
            and receipt["platform"] == "linux/amd64" and receipt["asset"] == ARCHIVE
            and re.fullmatch(r"[a-f0-9]{40}", receipt["source_sha"])
            and re.fullmatch(r"craft-platform-manager-v(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)",
                             receipt["release_tag"])
            and receipt["image_tag"] == "craft-platform-manager:" + receipt["release_tag"])
    for key, prefix in (("transfer_sha256", ""), ("payload_sha256", ""),
                        ("manifest_digest", "sha256:"), ("config_digest", "sha256:")):
        require(re.fullmatch(prefix + r"[a-f0-9]{64}", receipt[key]))


def local(root, receipt_path):
    require(root.is_dir() and not root.is_symlink() and receipt_path == root / RECEIPT)
    require({path.name for path in root.iterdir()} == {ARCHIVE, RECEIPT})
    require(all(p.is_file() and not p.is_symlink() for p in (root / ARCHIVE, receipt_path)))


def release_assets(release, receipt, receipt_hash, *, pending):
    expected = {ARCHIVE: "sha256:" + receipt["transfer_sha256"]}
    if not pending:
        expected[RECEIPT] = "sha256:" + receipt_hash
    require(type(release.get("id")) is int and release["id"] == receipt["draft_release_id"]
            and release.get("tag_name") == receipt["release_tag"]
            and release.get("target_commitish") == receipt["source_sha"]
            and release.get("draft") is pending and release.get("prerelease") is False
            and ((pending and release.get("published_at") is None)
                 or (not pending and release.get("immutable") is True
                     and release.get("published_at") is not None)))
    observed = {}
    ids = set()
    require(isinstance(release.get("assets"), list))
    for asset in release["assets"]:
        require(isinstance(asset, dict))
        name, ident = asset.get("name"), asset.get("id")
        require(isinstance(name, str) and name in expected and name not in observed
                and asset.get("state") == "uploaded"
                and type(ident) is int and ident > 0 and ident not in ids)
        observed[name] = asset.get("digest")
        ids.add(ident)
    require(observed == expected)


def main(args):
    operation, root, receipt_path, *extra = args
    root, receipt_path = Path(root), Path(receipt_path)
    local(root, receipt_path)
    data, receipt = document(receipt_path)
    check_receipt(receipt)
    if operation in ("pending", "final") and len(extra) == 1:
        _, release = document(Path(extra[0]))
        release_assets(release, receipt, hashlib.sha256(data).hexdigest(),
                       pending=operation == "pending")
    else:
        require(operation == "local" and not extra)


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (OSError, ValueError, KeyError, TypeError):
        raise SystemExit("Invalid immutable Manager release inventory") from None
