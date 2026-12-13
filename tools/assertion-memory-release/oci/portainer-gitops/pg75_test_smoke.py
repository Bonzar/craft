"""Read back one correction in a disposable PG17 from a signed Base TEST candidate."""
import argparse
import json
from pathlib import Path
import re
import subprocess


def output(*args):
    return subprocess.check_output(args, text=True)


def verify_running(container, image, source, socket):
    if (not re.fullmatch(r'ghcr\.io/bonzar/assertion-memory@sha256:[a-f0-9]{64}',image)
            or not re.fullmatch(r'[a-f0-9]{40}',source)
            or not re.fullmatch(r'[a-f0-9]{64}',container)):
        raise ValueError('expected immutable Base digest, source and container IDs')
    subprocess.run(['gh','attestation','verify','oci://'+image,'--repo','Bonzar/craft',
                    '--signer-workflow','Bonzar/craft/.github/workflows/prepare-craft-release-image.yml',
                    '--source-ref','refs/heads/main','--source-digest',source,'--signer-digest',source,
                    '--deny-self-hosted-runners'], check=True, stdout=subprocess.DEVNULL)
    [target] = json.loads(output('docker','container','inspect',container))
    [expected] = json.loads(output('docker','image','inspect',image))
    if (target['Image'] != expected['Id'] or image not in expected.get('RepoDigests',[])
            or expected['Config']['Labels'].get('org.opencontainers.image.revision') != source
            or target['HostConfig']['NetworkMode'] != 'none' or not target['State']['Running']):
        raise ValueError('isolated running image differs from attested candidate')
    mounts = [mount for mount in target.get('Mounts',[])
              if mount.get('Destination') == '/run/craft-base-postgres']
    if len(mounts)!=1 or (mounts[0].get('Type'),mounts[0].get('Source'),mounts[0].get('RW')) != (
            'bind',str(socket),False):
        raise ValueError('running Base does not bind the same disposable PG socket directory')
    receipt = json.loads(output('docker','exec',container,'python3','-B','-m',
                                'prototypes.assertion_memory.portable_runtime','--storage-preflight'))
    if (receipt.get('stage'), receipt.get('backend'), receipt.get('migration_version'),
            receipt.get('candidate_ready')) != ('test','postgresql',75,True):
        raise ValueError('live Base did not preflight PostgreSQL ledger 75')


def verify_readback(connect, event, thought, quote):
    with connect() as db:
        if db.execute('SELECT current_database(), inet_server_addr() IS NULL').fetchone() != (
                'assertion_pg75_sol_fixture', True):
            raise ValueError('expected disposable Unix-socket PG75')
        rows = db.execute('''SELECT u.prior_version,u.version,v.payload::jsonb,j.status,j.lease_token
            FROM pg72_data_test.memory_current_capture_updates u
            JOIN pg72_data_test.memory_thought_versions v USING(thought_id,version)
            JOIN pg72_data_test.memory_capture_jobs j ON j.event_id=u.event_id
            WHERE u.event_id=%s AND u.thought_id=%s''',(event,thought)).fetchall()
        if len(rows)!=1:
            raise ValueError('expected exactly one persisted publication')
        prior, version, card, state, lease = rows[0]
        basis, link = card['bases']
        if ((prior,version,state,lease)!=(1,2,'completed',None)
                or (basis['event_id'],basis['meaning'],basis['span']) != (
                    event,quote,{'start':0,'end':len(quote)})
                or (link['thought_id'],link['version'])!=(thought,1)):
            raise ValueError('persisted correction or provenance differs')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('container','image','source','event','thought','quote'):
        parser.add_argument('--'+arg, required=True)
    parser.add_argument('--socket', type=Path, required=True)
    args = parser.parse_args()
    if not args.socket.is_absolute() or not (args.socket/'.s.PGSQL.5432').is_socket():
        parser.error('private disposable PG17 Unix socket required')
    verify_running(args.container,args.image,args.source,args.socket.resolve(strict=True))
    from psycopg import connect
    verify_readback(lambda: connect(host=str(args.socket),port=5432,dbname='assertion_pg75_sol_fixture',
                                    user='postgres',connect_timeout=3),args.event,args.thought,args.quote)
    print(json.dumps(dict(stage='test',backend='postgresql',image=args.image,
                          source=args.source,event=args.event,thought=args.thought,
                          versions=[1,2],publication_count=1,fresh_connection=True),sort_keys=True))


if __name__ == '__main__':
    main()
