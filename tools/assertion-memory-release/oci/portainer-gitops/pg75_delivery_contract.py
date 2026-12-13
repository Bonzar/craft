"""Render the ordinary, protected Base TEST PostgreSQL delivery."""
from pathlib import Path
from posixpath import normpath

from pg75_evidence import NAMES, validate


SETTINGS_TARGET = '/run/craft-base-settings.json'
SQLITE_SETTINGS = dict(type='bind', source='/run/craft-runtime/test/base/settings.json',
                       target=SETTINGS_TARGET, read_only=True, bind={'create_host_path':False})
PG_SETTINGS = SQLITE_SETTINGS | {'source':'/run/craft-runtime/test/base/settings.pg77.json'}
EXPECTED_STORAGE = 'ASSERTION_RUNTIME_EXPECT_STORAGE=postgresql'
PG_SERVICES = {'base','base-pg','base-pg-init','base-pg-proof'}


def mounted(volumes, target):
    matches = []
    for entry in volumes:
        if isinstance(entry, dict):
            destination = entry.get('target')
        elif isinstance(entry, str):
            destination = entry.split(':', 2)[1] if ':' in entry else entry
        else:
            continue
        if isinstance(destination, str) and destination.startswith('/') \
                and normpath('/' + destination.lstrip('/')) == target:
            matches.append(entry)
    return matches


def volume(source, target, readonly=False):
    return dict(type='volume',source=source,target=target,read_only=readonly)


def attach_pg75_services(compose, tag, source, image, proof, *, previous_image):
    """Project the verified release and its TEST-only prerequisites together."""
    release_sha, config_sha = validate(proof, tag, source, image)
    services = compose['services']
    svc = services['base']
    environment, mounts = svc.get('environment'), svc.get('volumes')
    first_transition = set(services) == {'base'}
    expected_settings = SQLITE_SETTINGS if first_transition else PG_SETTINGS
    if (not isinstance(environment,list) or any(not isinstance(item,str) for item in environment)
            or [item for item in environment if item.split('=',1)[0]=='ASSERTION_RUNTIME_CONFIG']
                != ['ASSERTION_RUNTIME_CONFIG=' + SETTINGS_TARGET]
            or not isinstance(mounts,list) or mounted(mounts, SETTINGS_TARGET) != [expected_settings]):
        raise ValueError('expected protected Base TEST settings bind')
    if first_transition:
        mounts[mounts.index(SQLITE_SETTINGS)] = PG_SETTINGS
    else:
        init_mounts = services['base-pg-init'].get('volumes')
        if not isinstance(init_mounts, list) or mounted(init_mounts, SETTINGS_TARGET) != [PG_SETTINGS]:
            raise ValueError('expected protected Base TEST settings bind in init')
    expectation = [item for item in environment if item.split('=',1)[0]=='ASSERTION_RUNTIME_EXPECT_STORAGE']
    if expectation not in ([], [EXPECTED_STORAGE]):
        raise ValueError('unexpected Base TEST storage override')
    if not expectation:
        environment.append(EXPECTED_STORAGE)

    volumes=compose.setdefault('volumes',{})
    data,socket,roles = ('craft-base-pg75-test-data','craft-base-pg75-test-socket','craft-base-pg75-test-roles')
    names = {kind:f'craft-base-test-{kind}-'+image.rsplit(':',1)[1] for kind in ('release-proof','release-trust')}
    for kind, name in names.items():
        destination = '/run/craft-base-' + kind
        previous = f'craft-base-test-{kind}-'+previous_image.rsplit(':',1)[1]
        prior = mounted(mounts, destination)
        if prior not in ([], [volume(previous, destination, True)]):
            raise ValueError('conflicting Base TEST evidence mount')
        if not prior:
            mounts.append(volume(name, destination, True))
        elif previous != name:
            mounts[mounts.index(prior[0])] = volume(name, destination, True)
            if volumes.pop(previous, None) != {'name':previous}:
                raise ValueError('unexpected Base TEST evidence volume definition')
    for name in (data,socket,roles,*names.values()):
        if volumes.setdefault(name,{'name':name})!={'name':name}:
            raise ValueError('unexpected Base TEST PostgreSQL volume definition')
    socket_mount = volume(socket,'/run/craft-base-postgres',True)
    for mount in (socket_mount, volume(roles,'/run/craft-pg75-test',True)):
        prior = mounted(mounts,mount['target'])
        if not prior:
            mounts.append(mount)
        elif prior != [mount]:
            raise ValueError('conflicting Base TEST PostgreSQL volume')

    completed = {'condition':'service_completed_successfully'}
    deps = {'base-pg-init':completed}
    if svc.setdefault('depends_on',deps)!=deps:
        raise ValueError('conflicting Base TEST init dependency')
    server = Path(__file__).with_name('pg75-test-postgres.sh').read_text().replace('$','$$')
    services['base-pg']=dict(
        image='docker.io/library/postgres@sha256:c7a16500f728a9c09731e772f228ee7a29615585e8019772f05b620522f62d03',
        network_mode='none',read_only=True,tmpfs=['/tmp'],
        entrypoint=['/bin/sh','-ec',server,'pg75-server',server],
        volumes=[volume(data,'/var/lib/postgresql/data'),volume(socket,'/run/craft-base-postgres')],
        healthcheck=dict(test=['CMD','pg_isready','-h','/run/craft-base-postgres','-U','postgres'],
                         interval='2s',timeout='2s',retries=30))
    network = 'base-pg-proof-egress'
    if compose.setdefault('networks',{}).setdefault(network,{'driver':'bridge'}) != {'driver':'bridge'}:
        raise ValueError('unexpected Base TEST evidence network')
    producer = Path(__file__).with_name('pg75-test-evidence.sh').read_text().replace('$','$$')
    services['base-pg-proof']=dict(
        image='docker.io/curlimages/curl@sha256:43ebaa53d3806db6b1ce4353b6b26ae638ec1c167ee351524b05690f988bb20d',
        platform='linux/amd64',user='0:0',read_only=True,tmpfs=['/tmp:exec','/root'],networks=[network],
        security_opt=['no-new-privileges:true'],cap_drop=['ALL'],
        entrypoint=['/bin/sh','-ec',producer],
        volumes=[volume(name,'/'+kind) for kind,name in names.items()],
        environment=dict(CRAFT_RECEIPT_SHA=release_sha,
                         CRAFT_IMAGE_SHA=image.rsplit(':',1)[1],CRAFT_SOURCE_SHA=source,
                         **dict(zip(('CRAFT_RECEIPT','CRAFT_MANIFEST','CRAFT_RECEIPT_BUNDLE','CRAFT_IMAGE_BUNDLE'),
                                    (proof[name] for name in NAMES)))))
    services['base-pg-init']=dict(image=image,network_mode='none',user='0:0',
        read_only=True,security_opt=['no-new-privileges:true'],
        entrypoint=['/usr/local/bin/python3','-B','-m','prototypes.assertion_memory.pg75_test_init'],
        volumes=[socket_mount,volume(roles,'/run/craft-pg75-test'),PG_SETTINGS],
        environment={'CRAFT_TEST_CONFIG_SHA256':config_sha},
        depends_on={'base-pg':{'condition':'service_healthy'},'base-pg-proof':completed})
