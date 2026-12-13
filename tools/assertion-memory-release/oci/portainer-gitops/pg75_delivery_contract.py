"""Check the pre-provisioned PG75 binds inside the ordinary Base TEST release."""
import base64
import json
import subprocess
from pathlib import Path

from advance import no_duplicates


PG_TEST_BINDS = {
    '/run/craft-base-settings.json': 'settings.json',
    '/run/craft-base-release': 'release-proof',
    '/run/craft-base-release-trust': 'release-trust',
}
EXPECTED_STORAGE = 'ASSERTION_RUNTIME_EXPECT_STORAGE=postgresql'


def require_pg_test_layout(service):
    """Provisioning remains with the existing protected TEST runtime owner."""
    environment = service.get('environment')
    if (not isinstance(environment,list)
            or 'ASSERTION_RUNTIME_CONFIG=/run/craft-base-settings.json' not in environment
            or any(not isinstance(item,str) for item in environment)):
        raise ValueError('expected existing Base TEST runtime configuration')
    volumes = service.get('volumes', [])
    for target, relative in PG_TEST_BINDS.items():
        matching = [volume for volume in volumes if
                    (isinstance(volume,dict) and volume.get('target') == target)
                    or (isinstance(volume,str) and target in volume.split(':')[1:2])]
        if (len(matching)!=1 or not isinstance(matching[0],dict)
                or matching[0].get('type')!='bind' or matching[0].get('read_only') is not True
                or matching[0].get('source')!='/run/craft-runtime/test/base/'+relative):
            raise ValueError('protected Base TEST PostgreSQL bind missing: '+target)
        if relative != 'settings.json' and matching[0].get('bind') != {'create_host_path':False}:
            raise ValueError('PostgreSQL TEST mount must refuse missing host paths: '+target)
    existing = [item for item in environment
                if item.split('=',1)[0]=='ASSERTION_RUNTIME_EXPECT_STORAGE']
    if existing != [EXPECTED_STORAGE]:
        raise ValueError('protected Base TEST must explicitly require PostgreSQL before delivery')


def attach_pg75_services(compose):
    """Render only fixed TEST sidecars in the same Base stack."""
    services = compose['services']
    svc = services['base']
    require_pg_test_layout(svc)
    names = ('craft-base-pg75-test-data','craft-base-pg75-test-socket','craft-base-pg75-test-roles')
    data,socket,roles = names
    def volume(source,target,readonly=False):
        return dict(type='volume',source=source,target=target,read_only=readonly)
    mounts = (volume(socket,'/run/craft-base-postgres',True),
              volume(roles,'/run/craft-pg75-test',True))
    for mount in mounts:
        matches = [x for x in svc['volumes'] if isinstance(x,dict) and x.get('target')==mount['target']]
        if not matches:
            svc['volumes'].append(mount)
        elif matches!=[mount]:
            raise ValueError('conflicting Base TEST PostgreSQL volume')
    deps = {'base-pg-init':{'condition':'service_completed_successfully'}}
    if svc.get('depends_on', deps)!=deps:
        raise ValueError('conflicting Base TEST init dependency')
    svc['depends_on']=deps
    volumes=compose.setdefault('volumes',{})
    for name in names:
        expected={'name':name}
        if volumes.setdefault(name,expected)!=expected:
            raise ValueError('unexpected Base TEST PostgreSQL volume definition')
    server = Path(__file__).with_name('pg75-test-postgres.sh').read_text()
    services['base-pg']=dict(
        image='docker.io/library/postgres@sha256:c7a16500f728a9c09731e772f228ee7a29615585e8019772f05b620522f62d03',
        network_mode='none',read_only=True,tmpfs=['/tmp'],
        entrypoint=['/bin/sh','-ec',server,'pg75-server',server],
        volumes=[volume(data,'/var/lib/postgresql/data'),volume(socket,'/run/craft-base-postgres')],
        healthcheck=dict(test=['CMD','pg_isready','-h','/run/craft-base-postgres','-U','postgres'],
                         interval='2s',timeout='2s',retries=30))
    services['base-pg-init']=dict(image=svc['image'],network_mode='none',user='0:0',
        read_only=True,security_opt=['no-new-privileges:true'],
        entrypoint=['/usr/local/bin/python3','-B','-m','prototypes.assertion_memory.pg75_test_init'],
        volumes=[mounts[0],volume(roles,'/run/craft-pg75-test')],
        depends_on={'base-pg':{'condition':'service_healthy'}})


if __name__ == '__main__':
    path='repos/Bonzar/craft/contents/compose.json?ref=delivery%2Fportainer%2Fbase-test'
    response=json.loads(subprocess.check_output(['gh','api',path]))
    compose=json.loads(base64.b64decode(response['content']),object_pairs_hook=no_duplicates)
    if set(compose['services']) not in ({'base'},{'base','base-pg','base-pg-init'}):
        raise ValueError('expected one pre-provisioned Base TEST service')
    require_pg_test_layout(compose['services']['base'])
