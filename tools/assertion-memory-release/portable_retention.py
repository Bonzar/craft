"""Read-only qualification of a portable release against independent admission.

There is deliberately no removal entry point: the installed root witness does
not yet recognize portable stores. The controller must supply the trusted,
separate admission directory, never an archive/request value.
"""
import hashlib
import json
import os
from pathlib import Path
import re

from release_retention import lock_identity, safe_root, trusted_file

_PAIR_FIELDS = {
    'base_revision': 40, 'base_sha': 64, 'visual_revision': 40,
    'visual_sha': 64, 'runtime_sha': 64, 'requirements_sha': 64,
}
_NAME = re.compile(r'[a-f0-9]{40}-[a-f0-9]{64}\Z')


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':')).encode('ascii') + b'\n'


def _pair(path, owner):
    data = trusted_file(path / '.portable-pair-v1.json', owner, 1024)
    value = json.loads(data)
    if (type(value) is not dict or set(value) != set(_PAIR_FIELDS)
            or any(type(value[k]) is not str or len(value[k]) != n
                   or not re.fullmatch(r'[a-f0-9]+', value[k])
                   for k, n in _PAIR_FIELDS.items())
            or _canonical(value) != data
            or value['base_revision'] + '-' + hashlib.sha256(data).hexdigest() != path.name
            or trusted_file(path / '.prepared-v1', owner, 3) != b'ok\n'):
        raise ValueError('portable_retention_pair_identity')
    return value


def _admitted(path, receipt_dir, owner):
    expected = {'schema': 1, 'kind': 'portable-pair-admission', 'release': path.name,
                'identity': _pair(path, owner)}
    # Canonical byte equality rejects duplicates, extra fields and type confusion.
    if trusted_file(receipt_dir / (path.name + '.json'), 0, 2048) != _canonical(expected):
        raise ValueError('portable_retention_admission')


def qualify_after_commit(root, *, lock_fd, committed_name, candidate_name, receipt_dir):
    """Return the validated path; NOT a license to unlink. No mutations occur."""
    root, receipt_dir = Path(root), Path(receipt_dir)
    owner = os.geteuid()
    if (not root.is_absolute() or not receipt_dir.is_absolute()
            or receipt_dir == root or root in receipt_dir.parents
            or receipt_dir in root.parents):
        raise ValueError('portable_retention_scope')
    # Every ancestor of the independent ledger must also be root-controlled.
    for parent in (*reversed(receipt_dir.parents), receipt_dir):
        safe_root(parent, 0)
    safe_root(root, owner)
    lock_identity(root, lock_fd, owner)
    directory = root / 'releases'
    store = safe_root(directory, owner)
    if (not isinstance(committed_name, str) or not _NAME.fullmatch(committed_name)
            or not isinstance(candidate_name, str) or not _NAME.fullmatch(candidate_name)
            or candidate_name == committed_name):
        raise ValueError('portable_retention_candidate')
    active, candidate = directory / committed_name, directory / candidate_name
    pointer = root / 'current'
    def settled():
        if (os.path.lexists(root / '.activation-pending-v1') or not pointer.is_symlink()
                or pointer.readlink() not in (active, Path('releases') / committed_name)):
            raise ValueError('portable_retention_unsettled')
    settled()
    active_meta, candidate_meta = safe_root(active, owner), safe_root(candidate, owner)
    if (active_meta.st_dev != store.st_dev or candidate_meta.st_dev != store.st_dev
            or os.path.ismount(candidate)):
        raise ValueError('portable_retention_mount')
    _admitted(active, receipt_dir, owner)
    _admitted(candidate, receipt_dir, owner)
    lock_identity(root, lock_fd, owner)
    settled()
    if not all(os.path.samestat(meta, path.lstat())
               for path, meta in ((directory, store), (active, active_meta), (candidate, candidate_meta))):
        raise ValueError('portable_retention_replaced')
    return candidate


def layout(path, owner):
    """Bind the prepared Base revision and generated Visual physical target."""
    from release_retention import BASE_NAME
    ident = _pair(path, owner)
    if not BASE_NAME.fullmatch(path.name):
        raise ValueError('portable_layout_name')
    base, visual = path / 'base', path / 'visual'
    for directory in (base, visual, visual / 'releases'):
        safe_root(directory, owner)
    if trusted_file(base / 'REVISION', owner, 41) != ident['base_revision'].encode() + b'\n':
        raise ValueError('portable_layout_base')
    for parent in (base/'prototypes',base/'prototypes'/'assertion_memory'):
        safe_root(parent,owner)
    for member in (base/'prototypes'/'assertion_memory'/'portable_runtime.py',
                   visual/'asset-origin.py',visual/'sites-shell.mjs'):
        if not trusted_file(member,owner,256_000):
            raise ValueError('portable_layout_runtime')
    pointer = visual / 'current'
    if not pointer.is_symlink() or pointer.lstat().st_uid != owner:
        raise ValueError('portable_layout_visual')
    target = os.readlink(pointer)
    if not re.fullmatch(r'releases/[a-f0-9]{64}', target):
        raise ValueError('portable_layout_visual')
    selected = visual / target
    safe_root(selected, owner)
    if set((visual / 'releases').iterdir()) != {selected}:
        raise ValueError('portable_layout_visual')
    manifest = trusted_file(selected / 'manifest.json', owner, 1024)
    document = json.loads(manifest)
    required = (r'index[.]html', r'assets/index-[A-Za-z0-9_-]+[.]js',
                r'assets/index-[A-Za-z0-9_-]+[.]css',
                r'assets/graph[.]worker-[A-Za-z0-9_-]+[.]js')
    if (hashlib.sha256(manifest).hexdigest() != selected.name
            or type(document) is not dict or len(document) != len(required)
            or _canonical(document) != manifest or any(sum(bool(re.fullmatch(p,k))
                for k in document) != 1 for p in required)):
        raise ValueError('portable_layout_visual')
    safe_root(selected/'assets',owner)
    for member, pin in document.items():
        if (type(pin) is not str or not re.fullmatch(r'[a-f0-9]{64}',pin)
                or hashlib.sha256(trusted_file(selected/member,owner,2_400_000)).hexdigest() != pin):
            raise ValueError('portable_layout_visual')
    if ({p.name for p in selected.iterdir()} != {'assets','index.html','manifest.json'}
            or {p.name for p in (selected/'assets').iterdir()} !=
            {Path(p).name for p in document if p.startswith('assets/')}):
        raise ValueError('portable_layout_visual')


def _retire(root, *, lock_fd, committed_name, candidate_name, receipt_dir, proof, approved_ca):
    from release_retention import eligible_tree, same_inventory, unlink_sealed
    args = dict(lock_fd=lock_fd, committed_name=committed_name,
                candidate_name=candidate_name, receipt_dir=receipt_dir)
    candidate = qualify_after_commit(root, **args)
    active = candidate.parent / committed_name
    for item in (candidate, active):
        layout(item, os.geteuid())
    meta = candidate.lstat()
    fd = os.open(candidate.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if not os.path.samestat(os.fstat(fd), candidate.parent.lstat()):
            return False
        def inventory():
            return eligible_tree(fd, candidate.name, meta, owner=os.geteuid(),
                                 allow_venv=True, approved_ca=approved_ca, portable=True)
        before = inventory()
        if proof('portable-pair', active, candidate, meta) is not True:
            return False
        qualify_after_commit(root, **args)
        for item in (candidate, active):
            layout(item, os.geteuid())
        if not same_inventory(before, inventory()):
            return False
        unlink_sealed(fd, candidate.name, meta, before)
        os.fsync(fd)
        return True
    finally:
        os.close(fd)


def retire_after_commit(root, *, lock_fd, committed_name, candidate_name, scope):
    """Production-facing callback: fixed socket, scope and root-owned ledger."""
    from release_retention import CONFIG, approved_base_ca, host_proof
    if scope not in ('portable-test', 'portable-prod'):
        raise ValueError('portable_retention_scope')
    return _retire(root, lock_fd=lock_fd, committed_name=committed_name,
                   candidate_name=candidate_name, receipt_dir=CONFIG / (scope + '.admissions'),
                   proof=host_proof(scope, lock_fd),
                   approved_ca=approved_base_ca('base-' + scope.split('-', 1)[1]))


def after_commit(root, *, lock_fd, committed_name, previous_name, scope):
    """Retire only the exact predecessor captured under the same writer lock.

    Return a fixed diagnostic; never turn cleanup trouble into a failed release.
    Absence of independently provisioned authority is the safe default.
    """
    from release_retention import CONFIG, safe_root, trusted_file
    if scope not in ('portable-test', 'portable-prod'):
        return 'deferred'
    if previous_name is None or previous_name == committed_name:
        return 'no-predecessor'
    try:
        safe_root(CONFIG, 0)
        flag = CONFIG / (scope + '.enabled')
        if not os.path.lexists(flag):
            return 'disabled'
        if trusted_file(flag, 0, 3) != b'on\n':
            return 'deferred'
        return ('removed' if retire_after_commit(root, lock_fd=lock_fd,
                committed_name=committed_name, candidate_name=previous_name, scope=scope)
                else 'deferred')
    except (OSError, ValueError, RuntimeError, TypeError):
        return 'deferred'
