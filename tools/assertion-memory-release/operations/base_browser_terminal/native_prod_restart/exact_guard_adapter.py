"""Verbatim helper bytes embedded by the offline source/hash composer."""

def _base_browser_sidecar_enabled(release=None):
    from hashlib import sha256
    import json
    import os
    from pathlib import Path
    import re
    import stat
    root=Path('/srv/assertion-release/production')
    marker=Path('/etc/assertion-release/production/base-browser-listener.json')
    try:
        marker.lstat()
    except FileNotFoundError:
        return False
    for parent in (marker.parent.parent,marker.parent):
        st=parent.lstat()
        if parent.resolve(strict=True)!=parent or not stat.S_ISDIR(st.st_mode) or st.st_uid!=0 or st.st_mode&0o022:
            raise ValueError('Untrusted native Base profile directory')
    def read(path, limit, *, profile=False):
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC)
        with os.fdopen(fd,'rb') as f:
            st=os.fstat(f.fileno())
            if (not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or st.st_mode&0o022
                    or not os.path.samestat(st,path.lstat())
                    or profile and (st.st_uid!=0 or stat.S_IMODE(st.st_mode)!=0o644)):
                raise ValueError('Untrusted native Base input')
            out=f.read(limit+1)
        if len(out)>limit:
            raise ValueError('Native Base input exceeds bound')
        return out
    def distinct(pairs):
        d=dict(pairs)
        if len(d)!=len(pairs):
            raise ValueError('Duplicate native Base marker field')
        return d
    conf=json.loads(read(marker,512,profile=True),object_pairs_hook=distinct)
    if (conf!={'binding':'dedicated-base-browser-v1','stage':'prod','version':1,
               'retired_graph_unit':'assertion-production-deploy-graph.service'}
            or type(conf['version']) is not int):
        raise ValueError('Unexpected root native Base marker')
    active=(root/'current').resolve(strict=True)
    if (active.parent!=root/'releases' or (root/'releases').resolve(strict=True)!=root/'releases'
            or not re.fullmatch(r'[0-9a-f]{40}-[0-9a-f]{64}',active.name)
            or release is not None and Path(release).resolve(strict=True)!=active):
        raise ValueError('Native mode release must be verified current')
    # The existing authority has already admitted exactly this current archive.
    # SHA256SUMS proves installed member bytes, not permission to run a release.
    manifest={}
    for line in read(active/'SHA256SUMS',5*1024*1024).decode('ascii').splitlines():
        digest, sep, entry=line.partition('  ')
        if not sep or not re.fullmatch(r'[a-f0-9]{64}',digest) or entry in manifest:
            raise ValueError('Unexpected native Base manifest')
        manifest[entry]=digest
    flag='BASE_BROWSER_LISTENER_CONTRACT'
    if './'+flag not in manifest:
        if flag in manifest or (active/flag).exists() or (active/flag).is_symlink():
            raise ValueError('Unsealed native capability')
        return False
    for name, bound in [(flag,128),
        ('prototypes/assertion_memory/http_server.py',65536),
        ('prototypes/assertion_memory/browser_prod_binding.py',65536),
        ('prototypes/assertion_memory/base_browser_surface.py',65536)]:
        raw=read(active/name,bound)
        if (name in manifest or sha256(raw).hexdigest()!=manifest.get('./'+name)
                or name==flag and raw!=b'assertion-memory-base-browser-listener-v1\n'):
            raise ValueError('Native Base member mismatch')
    if (root/'current').resolve(strict=True)!=active:
        raise ValueError('Native Base current changed')
    return True


def _base_browser_local_closed(port):
    import errno
    import socket
    with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as probe:
        probe.settimeout(0.35)
        return probe.connect_ex(('127.0.0.1', port))==errno.ECONNREFUSED
def _base_browser_restart_selected():
    expected=('assertion-production-deploy-mcp.service','assertion-production-deploy-graph.service')
    if NEW!=expected:
        raise ValueError('Unexpected fixed Base units')
    # The existing protected settled handler verified current and owns the
    # native transition fence before calling this no-input adapter.
    if _base_browser_sidecar_enabled():
        run([*userctl(False),'stop',NEW[1]],timeout=18)
        if not _base_browser_local_closed(8901):
            raise ValueError('Old user Graph listener still active')
        return run([*userctl(False),'restart',NEW[0]],timeout=18)
    # Restore historical non-capable archive: do not let native and legacy
    # owner writers overlap. With 8902 already absent keep original restart.
    from pathlib import Path
    profile_present=Path("/etc/assertion-release/production/base-browser-listener.json").exists()
    if profile_present and not _base_browser_local_closed(8902):
        run([*userctl(False),'stop',NEW[0]],timeout=18)
        if not _base_browser_local_closed(8902):
            raise ValueError('Native Base owner listener still active')
    return run([*userctl(False),'restart',*NEW],timeout=18)
