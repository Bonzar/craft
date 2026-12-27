"""Fetch an integrity-pinned npm release and build using only explicit inputs."""
import base64
import hashlib
import io
import subprocess
import tarfile
import tempfile
import urllib.request
from pathlib import Path

URL = 'https://registry.npmjs.org/@openai/codex/-/codex-0.180.0-linux-x64.tgz'
SRI = 'J4NDVus5omTCK+onN+a8KFUcXmP2ddc3FB/FPikrGQfIU5eJyMZ/5gu5bvp49+9pbbvx2YwO6VDMqmT+arcyQg=='
SHA = '046cfe6da4cb02263537141873d63f8a7b457062aabc4a47d99a08c37ccec51b'
BASE = 'python@sha256:d76f585fb0d5107dd47143da5e61554fd9cae656a30f3470f815cb8475769b6a'

def build():
    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp)
        with urllib.request.urlopen(URL, timeout=40) as response:
            payload = response.read(200_000_000)
        if hashlib.sha512(payload).digest() != base64.b64decode(SRI):
            raise ValueError('archive integrity')
        with tarfile.open(fileobj=io.BytesIO(payload), mode='r:gz') as tar:
            item = tar.getmember('package/vendor/x86_64-unknown-linux-musl/bin/codex')
            if not item.isfile() or item.size > 500_000_000:
                raise ValueError('invalid binary')
            binary = tar.extractfile(item).read()
        if hashlib.sha256(binary).hexdigest() != SHA:
            raise ValueError('binary integrity')
        (dest / 'codex').write_bytes(binary)
        (dest / 'codex').chmod(0o555)
        (dest / 'Dockerfile').write_text(
            f'FROM {BASE}\nCOPY codex /usr/local/bin/codex\n'
            f'LABEL io.bonzar.craft.codex.sha256="{SHA}"\n')
        subprocess.run(['docker','build','--network=none','--pull=false',
                        '--platform=linux/amd64','--quiet',tmp], check=True)

if __name__ == '__main__':
    build()
