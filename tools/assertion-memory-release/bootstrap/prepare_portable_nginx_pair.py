"""Stage real release-builder output with the ordinary portable installer; no deployment."""
import hashlib
import json
from pathlib import Path
import sys

from install_pair import install_new

def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()

def main():
    d=Path(sys.argv[1]).resolve(strict=True)
    revision=sys.argv[2]
    base=d/'base'/f'assertion-memory-qa-{revision}.tar.gz'
    visual=d/'visual.tar'
    runtime=d/'runtime'/'runtime.zip'
    lock=Path(sys.argv[3]).resolve(strict=True)
    expected=dict(tag='assertion-memory-visual-v98.0.0-review',revision=revision,
                  release_id='100',build_run_id='101',static_sha=sha(visual))
    install_new(root=d/'installed',base_archive=base,base_revision=revision,base_sha=sha(base),
                visual_archive=visual,visual_runtime=runtime,visual_expected=expected,
                runtime_sha=sha(runtime),wheelhouse=d/'wheelhouse',requirements=lock,
                requirements_sha=sha(lock),lane='test')

if __name__=='__main__':
    main()
