"""Collect the ordinary release's public proof for protected Base TEST delivery."""
import argparse
import base64
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import tempfile


NAMES = ('craft-oci-receipt.json', 'oci-manifest.json', 'receipt.bundle.jsonl', 'image.bundle.jsonl')
HEX = re.compile(r'[a-f0-9]{64}')
MAX_FILE = 65536


def encode(raw):
    if not 0 < len(raw) <= MAX_FILE:
        raise ValueError('Base TEST proof file exceeds the delivery limit')
    return base64.b64encode(raw).decode('ascii')


def validate(proof, tag, source, image):
    if type(proof) is not dict or set(proof) != set(NAMES):
        raise ValueError('expected exactly four signed Base TEST proof files')
    files = {}
    for name, value in proof.items():
        if type(value) is not str or len(value) > 4 * ((MAX_FILE + 2) // 3):
            raise ValueError('invalid Base TEST proof encoding')
        raw = base64.b64decode(value, validate=True)
        if encode(raw) != value:
            raise ValueError('noncanonical Base TEST proof encoding')
        files[name] = raw
    receipt = json.loads(files[NAMES[0]])
    profile = receipt['storage_profile_test']
    image_digest = 'sha256:' + sha256(files[NAMES[1]]).hexdigest()
    required = dict(repo='Bonzar/craft', product='base', release_tag=tag, source_sha=source,
                    image=image, image_digest=image_digest, anonymous_pull='PASS')
    if (image != 'ghcr.io/bonzar/assertion-memory@' + image_digest
            or any(receipt.get(key) != value for key, value in required.items())
            or any(profile.get(key) != value for key, value in dict(
                stage='test', authorization='base-actions-v1', profile='scoped_update',
                ledger_version=78, source_sha=source, image_digest=image_digest).items())
            or not HEX.fullmatch(profile.get('config_sha256', ''))):
        raise ValueError('Base TEST proof does not identify the exact release')
    return sha256(files[NAMES[0]]).hexdigest(), profile['config_sha256']


def collect(tag, source, image, receipt_digest):
    def attest(digest):
        # The REST response includes the bundle itself. Signed download URLs
        # can expire independently of the public immutable attestation.
        return subprocess.check_output([
            'gh', 'api', '--paginate', '-H', 'Cache-Control: no-cache',
            f'repos/Bonzar/craft/attestations/{digest}?per_page=30',
            '--jq', '.attestations[].bundle | select(type=="object") | @json'])

    with tempfile.TemporaryDirectory() as temporary:
        receipt = Path(temporary) / NAMES[0]
        subprocess.run(['gh', 'release', 'download', tag, '--repo', 'Bonzar/craft',
                        '--pattern', receipt.name, '--dir', temporary], check=True)
        raw = receipt.read_bytes()
        if receipt_digest != 'sha256:' + sha256(raw).hexdigest():
            raise ValueError('Base TEST receipt changed after release admission')
        manifest = subprocess.check_output(['docker', 'buildx', 'imagetools', 'inspect', '--raw', image])
        # Some clients append a display newline. Only accept bytes matching the protected digest.
        if manifest.endswith(b'\n') and image.endswith('@sha256:' + sha256(manifest[:-1]).hexdigest()):
            manifest = manifest[:-1]
        proof = dict(zip(NAMES, map(encode, (raw, manifest, attest(receipt_digest), attest(image.rsplit('@', 1)[1])))))
    validate(proof, tag, source, image)
    return proof


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('tag', 'source', 'image', 'receipt_digest'):
        parser.add_argument(name)
    args = parser.parse_args()
    print(json.dumps(collect(args.tag, args.source, args.image, args.receipt_digest), sort_keys=True))
