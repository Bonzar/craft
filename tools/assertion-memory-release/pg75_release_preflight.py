"""Read-only pre-attestation contract for the PG75 TEST profile of a Base release."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import tarfile
import tempfile

import base_payload
from release_core import unpack


MIGRATION = re.compile(
    r'prototypes/assertion_memory/db_adapters/postgres_migrations/([0-9]{4})_[a-z0-9_]+\.sql'
)
FILES_ROOT = PurePosixPath('opt/craft/base')
SEAL_PATH = FILES_ROOT / 'seal-review/receipt.json'


def digest(stream):
    return hashlib.file_digest(stream, 'sha256').hexdigest()


def canonical(document):
    return (json.dumps(document, sort_keys=True, separators=(',', ':')) + '\n').encode()


def migration_ledger(manifest):
    rows = sorted((int(match[1]), checksum) for path, checksum in manifest.items()
                  if (match := MIGRATION.fullmatch(str(path))))
    if [version for version, _ in rows] not in (list(range(1, 76)), list(range(1, 77)), list(range(1, 78)), list(range(1, 79))):
        raise ValueError('PG75 requires contiguous migrations 1 through 75, 76, 77 or 78')
    return rows


def verified_oci(transfer):
    with tarfile.open(transfer, 'r:*') as archive:
        def blob(descriptor, *, read_json=False):
            identifier = descriptor['digest']
            if not re.fullmatch('sha256:[0-9a-f]{64}', identifier):
                raise ValueError('invalid OCI digest')
            entry = archive.getmember('blobs/sha256/' + identifier[7:])
            if not entry.isfile() or entry.size != descriptor['size']:
                raise ValueError('invalid OCI blob size or type')
            with archive.extractfile(entry) as stream:
                if digest(stream) != identifier[7:]:
                    raise ValueError('OCI blob digest mismatch')
                if read_json:
                    if entry.size > 1024 * 1024:
                        raise ValueError('OCI metadata too large')
                    stream.seek(0)
                    return json.load(stream)
        index = json.load(archive.extractfile('index.json'))
        [manifest] = index['manifests']
        if manifest['mediaType'] != 'application/vnd.oci.image.manifest.v1+json':
            raise ValueError('expected one OCI image manifest')
        image = blob(manifest, read_json=True)
        config = blob(image['config'], read_json=True)
        if (config['os'], config['architecture']) != ('linux', 'amd64'):
            raise ValueError('PG75 image platform mismatch')
        for layer in image['layers']:
            blob(layer)
        return manifest['digest'], image['config']['digest'], config['config']['Labels']


def check_image_files(config_digest, files):
    container = subprocess.check_output(
        ['docker', 'create', '--network', 'none', '--read-only', config_digest], text=True
    ).strip()
    seen = set()
    seal = None
    try:
        with subprocess.Popen(['docker', 'export', container], stdout=subprocess.PIPE) as export:
            with tarfile.open(fileobj=export.stdout, mode='r|') as image:
                for member in image:
                    path = PurePosixPath(member.name)
                    if not path.is_relative_to(FILES_ROOT) or member.isdir():
                        continue
                    name = path.relative_to(FILES_ROOT)
                    if '..' in name.parts or name in seen or not member.isfile():
                        raise ValueError('unexpected image member type or path')
                    seen.add(name)
                    with image.extractfile(member) as stream:
                        actual = digest(stream)
                    if path == SEAL_PATH:
                        seal = actual
                    elif name == PurePosixPath('seal-review/receipt.sig') or name == PurePosixPath('seal-review/review-public.pem'):
                        continue
                    elif files.get(name) != actual:
                        raise ValueError(f'image payload mismatch: {name}')
            if export.wait():
                raise ValueError('image export failed')
    finally:
        subprocess.run(['docker', 'rm', container], check=True, stdout=subprocess.DEVNULL)
    if files.keys() - seen:
        raise ValueError('image is missing payload files')
    return seal


def stage(archive, transfer, source, payload_hash, stage_name):
    if stage_name != 'test' or not re.fullmatch('[0-9a-f]{40}', source):
        raise ValueError('requires exact source pin and TEST scope')
    with tempfile.TemporaryDirectory() as temporary, archive.open('rb') as stream:
        payload = unpack(stream, Path(temporary), payload_hash, base_payload.SPEC)
        base_payload.validate(payload, source, payload_hash)
        base_payload.require_native_artifact(payload)
        files = base_payload.read_manifest(payload)
        ledger = migration_ledger(files)
        with (payload / 'SHA256SUMS').open('rb') as manifest:
            manifest_hash = digest(manifest)
        files[PurePosixPath('SHA256SUMS')] = manifest_hash
        oci, config, labels = verified_oci(transfer)
        if labels.get('org.opencontainers.image.revision') != source:
            raise ValueError('OCI source pin mismatch')
        with archive.open('rb') as archived:
            if digest(archived) != payload_hash:
                raise ValueError('archive digest changed')
        if labels.get('io.github.bonzar.craft.payload.sha256') != payload_hash:
            raise ValueError('OCI archive digest binding mismatch')
        seal = check_image_files(config, files)
    return {
        'schema_version': 1, 'purpose': 'base-storage-profile-preflight',
        'product': 'base', 'stage': 'test', 'profile': 'scoped_update',
        'source_sha': source, 'payload_sha256': payload_hash,
        'payload_manifest_sha256': manifest_hash, 'image_digest': oci,
        'image_config_digest': config, 'ledger_version': len(ledger),
        'ledger_sha256': hashlib.sha256(canonical(ledger)).hexdigest(),
        'observed_seal_sha256': seal, 'qualification': 'pending'
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path, required=True)
    parser.add_argument('--transfer', type=Path, required=True)
    parser.add_argument('--source', required=True)
    parser.add_argument('--payload-sha256', required=True)
    parser.add_argument('--stage', required=True, choices=['test'])
    parser.add_argument('--release-gate', action='store_true')
    args = parser.parse_args()
    print(canonical(stage(args.archive, args.transfer, args.source, args.payload_sha256, args.stage)).decode(), end='')
    if args.release_gate:
        parser.exit(1, 'PG75: protected seal, launch permit and live PostgreSQL evidence are required before Base attestation\n')


if __name__ == '__main__':
    main()
