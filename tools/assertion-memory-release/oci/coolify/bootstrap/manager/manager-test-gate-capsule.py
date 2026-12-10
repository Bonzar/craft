"""Validate the optional TEST companion; no host actions or signing."""
import gzip
import hashlib
import io
import json
from pathlib import Path
import re
import sys
import tarfile

ASSET = "craft-native-gate-test-capsule.tar.gz"
ARCHIVE = "craft-platform-manager-linux-amd64.tar.gz"
RECEIPT = "craft-oci-receipt.json"
SCHEMA = "craft.test-native-gate-capsule/v1"
FILE_LIMITS = {"manifest.json": 4096, "gateway.py": 262144,
               "render_systemd.py": 65536, "requirements.txt": 16384}
ARCHIVE_LIMIT = 1 << 20


def require(ok):
    if not ok:
        raise ValueError("Invalid Manager TEST gate capsule or release inventory")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _unique(pairs):
    out = {}
    for k,v in pairs:
        require(k not in out)
        out[k] = v
    return out


def json_bytes(data):
    return json.loads(data, object_pairs_hook=_unique)


def inspect(path, source):
    require(type(source) is str and re.fullmatch(r"[a-f0-9]{40}", source))
    path = Path(path)
    require(path.name == ASSET and not path.is_symlink() and path.is_file()
            and 0 < path.stat().st_size <= ARCHIVE_LIMIT)
    with path.open("rb") as f:
        compressed = f.read(ARCHIVE_LIMIT + 1)
    return inspect_bytes(compressed, source)


def inspect_bytes(compressed, source):
    require(type(source) is str and re.fullmatch(r"[a-f0-9]{40}", source))
    require(type(compressed) is bytes and 0 < len(compressed) <= ARCHIVE_LIMIT)
    with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as f:
        raw = f.read(ARCHIVE_LIMIT + 1)
    require(len(raw) <= ARCHIVE_LIMIT)
    files = {}
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tar:
        for member in tar:
            require(member.name in FILE_LIMITS and member.name not in files
                    and member.type in (tarfile.REGTYPE, tarfile.AREGTYPE)
                    and member.pax_headers == {} and member.sparse is None
                    and member.offset_data - member.offset == 512
                    and member.mode == 0o644 and 0 < member.size <= FILE_LIMITS[member.name])
            with tar.extractfile(member) as f:
                files[member.name] = f.read()
            require(len(files[member.name]) == member.size)
        # No hidden concatenated archive or unsupported trailing metadata.
        require(len(raw) - tar.offset >= 1024 and not any(raw[tar.offset:]))
    require(set(files) == set(FILE_LIMITS))
    manifest_data = files.pop("manifest.json")
    manifest = json_bytes(manifest_data)
    require(type(manifest) is dict and set(manifest) == {"schema","stage","service","socket","source","files"})
    require((manifest["schema"],manifest["stage"],manifest["service"],manifest["socket"],manifest["source"])
            == (SCHEMA,"test","craft-codex-base-test.service","craft-codex-base-test.socket",source))
    require(manifest["files"] == {name:sha(data) for name,data in files.items()})
    return {"schema":SCHEMA,"stage":"test","source_sha":source,"asset":ASSET,
            "transfer_sha256":sha(compressed),"manifest_sha256":sha(manifest_data)}


def local(root, receipt):
    root = Path(root)
    path = root / ASSET
    expect_capsule = "gate_test_capsule" in receipt
    require(expect_capsule == (path.exists() or path.is_symlink()))
    if expect_capsule:
        require(not path.is_symlink() and receipt["gate_test_capsule"] == inspect(path, receipt["source_sha"]))
    return expect_capsule


def final_assets(release, receipt, receipt_hash, *, pending=False):
    expected = {ARCHIVE: "sha256:"+receipt["transfer_sha256"]}
    if not pending:
        expected[RECEIPT] = "sha256:"+receipt_hash
    if "gate_test_capsule" in receipt:
        expected[ASSET] = "sha256:"+receipt["gate_test_capsule"]["transfer_sha256"]
    require(release.get("id") == receipt["draft_release_id"] and release.get("tag_name") == receipt["release_tag"]
            and release.get("target_commitish") == receipt["source_sha"])
    require(release.get("draft") is pending and release.get("prerelease") is False
            and ((pending and release.get("published_at") is None)
                 or (not pending and release.get("immutable") is True
                     and release.get("published_at") is not None)))
    observed = {}
    ids = set()
    for asset in release["assets"]:
        n, ident = asset.get("name"), asset.get("id")
        require(n in expected and n not in observed and asset.get("state") == "uploaded"
                and type(ident) is int and ident > 0 and ident not in ids)
        observed[n] = asset.get("digest")
        ids.add(ident)
    require(observed == expected)


if __name__ == "__main__":
    op, root, receipt_path, *args = sys.argv[1:]
    receipt_data = Path(receipt_path).read_bytes()
    receipt = json_bytes(receipt_data)
    if op == "local" and not args:
        print("capsule" if local(root, receipt) else "legacy")
    elif op in ("pending", "final") and len(args) == 1:
        final_assets(json_bytes(Path(args[0]).read_bytes()), receipt, sha(receipt_data),pending=op=="pending")
    else:
        raise SystemExit("invalid Manager TEST gate capsule verifier operation")
