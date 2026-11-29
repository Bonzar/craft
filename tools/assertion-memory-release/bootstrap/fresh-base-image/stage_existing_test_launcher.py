"""Inert TEST launcher staging, callable only from a trusted local provider.

The provider supplies an independently reviewed digest map, not one parsed
from the bundle. This function has no unit-publication or activation API.
"""
import hashlib
import os
import stat

PARENT = ('etc', 'assertion-release')
SLOT = 'existing-test-portable-launcher-staged-v1'
NAMES = ('base_image_hook.py', 'portable-base-image.json',
         'assertion-memory-portable-base.service.review')
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def _validated(files, reviewed_sha256):
    if (type(files) is not dict or type(reviewed_sha256) is not dict
            or files.keys() != set(NAMES) or reviewed_sha256.keys() != set(NAMES)):
        raise ValueError('expected exactly the three reviewed TEST files')
    items = tuple((name, files[name]) for name in NAMES)
    if any(type(raw) is not bytes or not 0 < len(raw) <= 65536
           or hashlib.sha256(raw).hexdigest() != reviewed_sha256[name]
           for name, raw in items):
        raise ValueError('wrong TEST launcher stage bytes')
    return items


def _trusted_directory(fd):
    st = os.fstat(fd)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o022:
        raise ValueError('untrusted TEST staging ancestry')


def _stage(parent, files, reviewed_sha256):
    items = _validated(files, reviewed_sha256)
    # The exclusive root-only directory is deliberately outside unit search
    # and contains no executable/install marker. An interrupted stage remains
    # inert and is never accepted or overwritten by retry.
    os.mkdir(SLOT, mode=0o700, dir_fd=parent)
    target = os.open(SLOT, DIRECTORY, dir_fd=parent)
    try:
        for name, raw in items:
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
            fd = os.open(name, flags, 0o600, dir_fd=target)
            with os.fdopen(fd, 'wb') as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
        os.fsync(target)
        os.fsync(parent)
    finally:
        os.close(target)


def stage_existing_test_launcher(files, *, reviewed_sha256):
    """Stage exact provider-approved content; never load the launcher."""
    if os.geteuid() != 0:
        raise PermissionError('trusted installed provider required')
    fds = [os.open('/', DIRECTORY)]
    try:
        _trusted_directory(fds[-1])
        for component in PARENT:
            fds.append(os.open(component, DIRECTORY, dir_fd=fds[-1]))
            _trusted_directory(fds[-1])
        _stage(fds[-1], files, reviewed_sha256)
    finally:
        for fd in reversed(fds):
            os.close(fd)
