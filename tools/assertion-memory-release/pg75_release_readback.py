"""Verify the same Base receipt and OCI after existing protected signing."""
import argparse
import json
from pathlib import Path
import re
import subprocess

from pg75_release_preflight import canonical


def verify(receipt, evidence, source, signer):
    if not all(re.fullmatch('[0-9a-f]{40}', value) for value in (source, signer)):
        raise ValueError('unresolved source or workflow pin')
    # Evidence must be supplied by the protected live gate in the same run.
    expected = json.loads(evidence.read_bytes())
    digests = ('payload_sha256', 'payload_manifest_sha256', 'ledger_sha256',
               'observed_seal_sha256', 'native_evaluation_sha256')
    if (any(expected.get(key) != value for key, value in {
        'schema_version': 1, 'product': 'base', 'stage': 'test', 'profile': 'scoped_update',
        'purpose': 'base-storage-profile-preflight', 'qualification': 'live-postgresql-pass',
        'ledger_version': 75, 'source_sha': source
    }.items()) or any(not re.fullmatch('[0-9a-f]{64}', expected.get(key) or '') for key in digests)):
        raise ValueError('protected PG75 evidence is incomplete')
    raw = receipt.read_bytes()
    document = json.loads(raw)
    if raw != canonical(document) or document.get('storage_profile_test') != expected:
        raise ValueError('Base receipt does not bind canonical PG75 evidence')
    image = document['image']
    image_digest = expected['image_digest']
    if (document.get('product') != 'base' or document.get('repo') != 'Bonzar/craft'
        or document.get('source_sha') != source or document.get('image_digest') != image_digest
        or document.get('payload_sha256') != expected['payload_sha256']
        or not re.fullmatch('sha256:[0-9a-f]{64}', image_digest)
        or image != 'ghcr.io/bonzar/assertion-memory@' + image_digest):
        raise ValueError('Base receipt OCI or source binding mismatch')
    for subject, filename in ((str(receipt.resolve()), 'release-craft-service.yml'),
                              ('oci://' + image, 'prepare-craft-release-image.yml')):
        subprocess.run([
            'gh', 'attestation', 'verify', subject, '--repo', 'Bonzar/craft',
            '--signer-workflow', 'Bonzar/craft/.github/workflows/' + filename,
            '--signer-digest', signer, '--source-digest', source,
            '--source-ref', 'refs/heads/main', '--deny-self-hosted-runners'
        ], check=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('receipt', type=Path)
    parser.add_argument('protected_evidence', type=Path)
    parser.add_argument('--source', required=True)
    parser.add_argument('--signer', required=True)
    args = parser.parse_args()
    verify(args.receipt, args.protected_evidence, args.source, args.signer)
