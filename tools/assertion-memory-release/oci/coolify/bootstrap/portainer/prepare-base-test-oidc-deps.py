"""One-shot staging for an isolated receiver's preverified offline packages."""
from hashlib import sha256
from pathlib import Path
import shutil
import subprocess
import sys

GH_SHA256 = "d7c84653fee9e492ca7da25ba8619635e9d7b6d6d7ce3f1f0e0dea67bb61675c"


def prepare(gh, wheelhouse, lock, output):
    if sha256(gh.read_bytes()).hexdigest() != GH_SHA256:
        raise ValueError("github_cli_checksum_mismatch")
    output.mkdir(mode=0o755, exist_ok=False)
    subprocess.run(
        [sys.executable, "-m", "pip", "--isolated", "--disable-pip-version-check",
         "install", "--no-index", "--only-binary=:all:", "--require-hashes", "--find-links",
         str(wheelhouse), "--target", str(output / "deps"), "-r", str(lock)],
        check=True,
    )
    binary = output / "gh"
    shutil.copyfile(gh, binary)
    binary.chmod(0o555)


if __name__ == "__main__":
    prepare(*map(Path, sys.argv[1:]))
