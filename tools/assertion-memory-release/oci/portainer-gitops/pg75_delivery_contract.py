"""Check the pre-provisioned PG75 binds inside the ordinary Base TEST release."""
import base64
import json
import subprocess

from advance import no_duplicates


PG_TEST_BINDS = {
    '/run/craft-base-settings.json': 'settings.json',
    '/run/craft-base-release': 'release-proof',
    '/run/craft-base-release-trust': 'release-trust',
    '/run/secrets/base-postgres.json': 'postgres/base-postgres.json',
    '/run/craft-base-postgres': 'postgres/socket',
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


if __name__ == '__main__':
    path='repos/Bonzar/craft/contents/compose.json?ref=delivery%2Fportainer%2Fbase-test'
    response=json.loads(subprocess.check_output(['gh','api',path]))
    compose=json.loads(base64.b64decode(response['content']),object_pairs_hook=no_duplicates)
    if set(compose['services']) != {'base'}:
        raise ValueError('expected one pre-provisioned Base TEST service')
    require_pg_test_layout(compose['services']['base'])
    raise ValueError('PG75 requires verified host preparation before the Base TEST ref can advance')
