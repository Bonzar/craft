"""Bind the existing immutable Base and packed Visual producers, without deploying."""
from dataclasses import dataclass
import hashlib
from pathlib import Path
import sys

HERE=Path(__file__).resolve().parent
sys.path[:0]=[str(HERE.parent),str(HERE.parent.parent/'assertion-memory-qa'),
              str(HERE.parent.parent/'assertion-memory-visual')]
import github_graph_preview as gh
from packed_release import named, download, PACK, MAX_TOTAL
from standalone_bundle import artifact_name, open_original
from types import SimpleNamespace
from update_pair import Pair


@dataclass(frozen=True)
class Binding:
    pair: Pair
    base_tag: str
    base_artifact: str
    base_zip_sha: str
    visual_tag: str
    visual_artifact: str
    visual_zip_sha: str
    inputs: dict


def bind(get, base_tag, visual_tag, destination, *, wheelhouse, requirements, requirements_sha, lane):
    """Called only from trusted release control; get is the existing restricted provider reader."""
    if (gh.product_of_tag(base_tag).workflow!='assertion-memory-base.yml'
            or gh.product_of_tag(visual_tag).workflow!='assertion-memory-visual.yml'):
        raise ValueError('expected exact Base and packed Visual tags')
    from importlib.machinery import SourceFileLoader
    ci=SourceFileLoader("portable_base_release_ci", str(HERE.parent.parent/"assertion-memory-qa"/"release-ci.py")).load_module()
    base, visual=(gh.from_tag(get,tag) for tag in (base_tag,visual_tag))
    if base['tag']!=base_tag or visual['tag']!=visual_tag:
        raise ValueError('unexpected original product binding')
    work=Path(destination)
    work.mkdir(mode=0o700)
    source=work/'base.zip'
    get(f'{gh.ROOT}/actions/artifacts/{base["artifact_id"]}/zip',source)
    with source.open('rb') as f:
        if hashlib.file_digest(f,'sha256').hexdigest()!=base['archive_sha']:
            raise ValueError('Base original ZIP changed')
    base_sha=ci.unpack_zip(source,work,base['revision'])
    name=artifact_name(visual['release_id'],visual['revision'])
    aid=named(get,f'{gh.ROOT}/actions/runs/{visual["build_run_id"]}/artifacts',name)
    packed,provider=download(get,gh.ROOT,work,aid,name,visual['revision'],visual['build_run_id'],PACK,MAX_TOTAL)
    expected,(static,runtime)=open_original(packed,SimpleNamespace(**visual),hashlib.sha256(packed).hexdigest())
    static_path,runtime_path=(work/n for n in ('visual.tar','runtime.zip'))
    for path,data in ((static_path,static),(runtime_path,runtime)):
        with path.open('xb') as f: f.write(data)
    pair=Pair(base['revision'],base_sha,visual['revision'],expected['static_sha'],
              hashlib.sha256(runtime).hexdigest(),requirements_sha)
    inputs=dict(base_tag=base_tag,base_archive=work/'release.tar.gz',base_revision=pair.base_revision,base_sha=pair.base_sha,
                visual_archive=static_path,visual_expected=expected,visual_runtime=runtime_path,
                runtime_sha=pair.runtime_sha,requirements_sha=requirements_sha,requirements=requirements,
                wheelhouse=wheelhouse,lane=lane)
    return Binding(pair,base_tag,base['artifact_id'],base['archive_sha'],visual_tag,aid,provider[7:],inputs)


def main(env):
    """Read-only CI rehearsal; no caller-supplied paths or deployment execution."""
    import json
    from tempfile import TemporaryDirectory
    # Use the same read-only provider transport used by configured release verify.
    sys.path.insert(0,str(HERE.parent/'experimental'))
    from configured_release_run import github_get
    if (env['GITHUB_REPOSITORY']!=gh.REPO or env['GITHUB_REF']!='refs/heads/main'
            or env['GITHUB_RUN_ATTEMPT']!='1' or env['GITHUB_EVENT_NAME']!='workflow_dispatch'):
        raise ValueError('unsupported portable review context')
    wheel_id=env['PORTABLE_OFFLINE_LOCK_SHA256']
    with TemporaryDirectory(prefix='pair-bind-',dir=env['RUNNER_TEMP']) as tmp:
        staged=Path(tmp)/'admitted'
        pair=bind(github_get(env['GH_TOKEN']),env['PORTABLE_BASE_TAG'],env['PORTABLE_VISUAL_TAG'],
                  staged, wheelhouse=Path(tmp)/'not-used',requirements=Path(tmp)/'not-used',
                  requirements_sha=wheel_id,lane='test')
        print(json.dumps({'scope':'review-only','release':pair.pair.name,
            'base_artifact':pair.base_artifact,'visual_artifact':pair.visual_artifact,
            'base_zip_sha':pair.base_zip_sha,'visual_zip_sha':pair.visual_zip_sha},
            sort_keys=True))


if __name__=='__main__':
    import os
    main(os.environ)
