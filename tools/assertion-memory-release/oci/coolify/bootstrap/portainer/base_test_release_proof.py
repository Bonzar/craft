"""Read-only verification of the Base OCI image and release receipt."""
import hashlib
import json
from pathlib import Path
import re
import subprocess

HEX = r"[a-f0-9]{40}"

def unique(pairs):
 d=dict(pairs)
 if len(d)!=len(pairs): raise ValueError('duplicate')
 return d
def verify_artifact(descriptor, *, gh_path, gh_sha256, signer_sha, image_bundle,
                    receipt, receipt_bundle, release, image_manifest=None, trusted_root=None,
                    run=subprocess.run):
    """Verify the image and its signed release mapping independently."""
    if (not re.fullmatch(HEX, signer_sha)
            or hashlib.sha256(Path(gh_path).read_bytes()).hexdigest() != gh_sha256):
        raise ValueError("untrusted_verifier")
    if release != (descriptor["release_id"], descriptor["tag"], descriptor["source"]):
        raise ValueError("release_identity_mismatch")
    if (image_manifest is None) != (trusted_root is None):
        raise ValueError("incomplete_offline_proof")
    options = []
    image_subject = "oci://" + descriptor["image"]
    if image_manifest is not None:
        digest = hashlib.sha256(Path(image_manifest).read_bytes()).hexdigest()
        if not descriptor["image"].endswith("@sha256:" + digest):
            raise ValueError("offline_manifest_digest_mismatch")
        image_subject = str(image_manifest)
        options = ["--custom-trusted-root", str(trusted_root)]
    for subject, bundle, workflow in (
        (image_subject, image_bundle, "prepare-craft-release-image.yml"),
        (str(receipt), receipt_bundle, "release-please.yml"),
    ):
        run([str(gh_path), "attestation", "verify", subject,
             "--repo", "Bonzar/craft",
             "--signer-workflow", f"Bonzar/craft/.github/workflows/{workflow}",
             "--signer-digest", signer_sha, "--source-digest", signer_sha,
             "--source-ref", "refs/heads/main", "--predicate-type", "https://slsa.dev/provenance/v1",
             "--deny-self-hosted-runners", "--bundle", str(bundle), *options],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=30, check=True)
    proof = json.loads(Path(receipt).read_text())
    if any(proof.get(key) != expected for key, expected in {
        "product": "base",
        "release_tag": descriptor["tag"],
        "source_sha": descriptor["source"],
        "image": descriptor["image"],
        "anonymous_pull": "PASS",
    }.items()):
        raise ValueError("signed_release_mapping_mismatch")

