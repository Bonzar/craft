"""Child entry point of the official isolated 11-scenario native eval, never a service."""
import json
import os
from pathlib import Path
import stat
import sys

from autocapture_replay import FIXTURE, ROOT

def canonical_synthetic_dir(work):
    path = Path(work).resolve(strict=True)
    info = path.stat()
    if (path == Path("/dev/shm") or not path.is_relative_to(Path("/dev/shm"))
            or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise ValueError("native synthetic audit requires a private isolated /dev/shm directory")
    return path

def main():
    if len(sys.argv) != 4 or sys.argv[2] != '--worker-config-json':
        raise ValueError("only a native synthetic source worker may use this launcher")
    case, config = sys.argv[1], json.loads(sys.argv[3])
    path = Path(config['db'])
    canonical_synthetic_dir(path.parent)
    if path.name != 'synthetic-batches.sqlite3' or path.is_symlink():
        raise ValueError("native synthetic audit database name is required")
    if config.get('processing_session_ids') != ['autocapture-fictional-' + case]:
        raise ValueError("exact fixture session required for native synthetic audit")
    sys.path.insert(0,str(ROOT))
    from isolated_model_attempt_evidence import install
    if not install(FIXTURE,case):
        raise RuntimeError("batch-attempt correlation is unavailable")
    sys.argv = [sys.argv[0], *sys.argv[2:]]
    from prototypes.assertion_memory.mcp_server import main as serve_worker
    serve_worker()

if __name__ == '__main__':
    main()
