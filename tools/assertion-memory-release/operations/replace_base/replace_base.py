"""Replace only managed Base application files and run the configured command."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--instance', type=Path, required=True)
    parser.add_argument('--artifact', type=Path, required=True)
    args = parser.parse_args()
    instance = args.instance.resolve(strict=True)
    source = args.artifact.resolve(strict=True)
    target = instance / 'app'
    if (not source.is_dir() or not instance.is_dir() or target.is_symlink()
            or source == instance or instance in source.parents or source in instance.parents):
        parser.error('expected a detached unpacked artifact and a dedicated instance app directory')
    # The existing protected launcher selects the instance and the already
    # admitted/unpacked artifact. This command comes from host configuration,
    # never from the artifact or a GitHub request field.
    with (instance / 'release.json').open(encoding='utf-8') as config:
        command = json.load(config)['launch']
    if not isinstance(command, list) or not command or not all(isinstance(x, str) and x for x in command):
        parser.error('expected a configured launch argument vector')
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(source, target, symlinks=True)
    subprocess.run(command, cwd=target, check=True)


if __name__ == '__main__':
    main()
