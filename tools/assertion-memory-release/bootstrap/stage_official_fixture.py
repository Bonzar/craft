"""Unpack only the two exact retained official artifacts into runner scratch."""
from hashlib import sha256
import json
from pathlib import Path
import sys
from zipfile import ZipFile

from install_pair import install_new

BASE_REV='9f4e95ddf7a5bcb99374f51fbdf0d19f81898da2'
BASE_SHA='9fa8cff42a79cad6bbea603857aefa810e4899dec2a137b063be8d5f16213c44'
VISUAL={'build_run_id':'46222953386','release_id':'462058468',
        'revision':'bb4758c8f3d8c16a7320241d51fac082786021f3',
        'static_sha':'dd58dd5df6f7b51f480ed5b03cf4f7271649cf5973ef41719f87377b47cb6a01',
        'tag':'assertion-memory-visual-v6.0.0'}
RUNTIME='49d5f0f74829624878950070494c8a5e0ef41d446fd9dd96d562022041da1c86'
OUTER={'base':'e8fa30f8515c097911e20e5cf6b787aec59798eb22849eec3c3ed0bd5ce2809d',
       'visual':'1e6657ee1cebfc849aa04cea35b0291826f8a32b403a5f446793477911e34e01'}


def main():
    root, lock=map(lambda p:Path(p).resolve(strict=True),sys.argv[1:])
    for role,digest in OUTER.items():
        if sha256((root/(role+'.zip')).read_bytes()).hexdigest()!=digest:
            raise RuntimeError('Official provider ZIP differs from checked digest')
    base=f'assertion-memory-qa-{BASE_REV}.tar.gz'
    with ZipFile(root/'base.zip') as z:
        if sorted(z.namelist())!=sorted([base,base+'.sha256']):
            raise RuntimeError('Unexpected Base provider members')
        (root/base).write_bytes(z.read(base))
    with ZipFile(root/'visual.zip') as z:
        if z.namelist()!=['visual-release.zip']:
            raise RuntimeError('Unexpected Visual provider members')
        (root/'packed.zip').write_bytes(z.read('visual-release.zip'))
    with ZipFile(root/'packed.zip') as z:
        if sorted(z.namelist())!=['release.json','runtime.zip','visual.tar']:
            raise RuntimeError('Unexpected packed Visual members')
        if json.loads(z.read('release.json'))!={'identity':VISUAL,'runtime_sha256':RUNTIME,
                                                  'schema':'visual-standalone-release-v1'}:
            raise RuntimeError('Official Visual descriptor differs')
        for name in ('runtime.zip','visual.tar'):
            (root/name).write_bytes(z.read(name))
    install_new(root=root/'installed',base_archive=root/base,base_revision=BASE_REV,base_sha=BASE_SHA,
                base_tag='assertion-memory-v8.0.0',visual_archive=root/'visual.tar',
                visual_runtime=root/'runtime.zip',visual_expected=VISUAL,runtime_sha=RUNTIME,
                lane='test',wheelhouse=root/'wheelhouse',requirements=lock,
                requirements_sha=sha256(lock.read_bytes()).hexdigest())


if __name__=='__main__':
    main()
