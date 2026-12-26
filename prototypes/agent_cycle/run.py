"""Explicit TEST entry point for a Cloud manager. No network or user input payloads."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

from cycle import Cycle
from projection import rows

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "core"))
from jarvis import manifest, mode
from jarvis.storage import Storage

SUITES = {"parser": ["tests.test_command_tree_craft"], "storage": ["tests.test_storage"],
          "manifest": ["tests.test_manifest"],
          "demo": ["discover", "-s", "prototypes/agent_cycle"]}
SLUG = "agent-cycle-test-v3"


def fingerprint():
    digest = hashlib.sha256()
    for path in sorted(Path(__file__).parent.glob("*.py")):
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    for relative in ("tests/test_storage.py", "tests/test_command_tree_craft.py",
                     "core/jarvis/storage.py", "core/jarvis/mode.py", "tests/test_manifest.py",
                     "core/jarvis/manifest.py", "modules/craft-task/module.toml"):
        digest.update((ROOT / relative).read_bytes())
    return digest.hexdigest()


def work(c, store):
    revision = fingerprint()
    pinned = store.read_json("source.json")
    if pinned is None and not c.events():
        store.write_json("source.json", revision)
    elif pinned != revision:
        raise ValueError("source changed, use an isolated run")
    for job in SUITES:
        c.open(job)
    for job, args in SUITES.items():
        if c.state(job) in ("review", "done"):
            continue
        attempt = c.claim(job)
        try:
            result = subprocess.run([sys.executable, "-B", "-m", "unittest", *args],
                                    cwd=ROOT, timeout=40, capture_output=True)
            ok = result.returncode == 0 and b"Ran 0 tests" not in result.stderr
            if job == "manifest":
                ok = ok and manifest.load(ROOT / "modules/craft-task").slug == "craft-task"
        except (subprocess.TimeoutExpired, OSError, ValueError):
            ok = False
        c.finish(job, attempt, "ok" if ok else "error")
        if not ok:
            raise ValueError("suite failed, see queue")
    if revision != fingerprint():
        raise ValueError("source changed")
    store.write_json("proposal.json", {"revision": revision, "change": "compact"})


def execute(command, c, store, verdict):
    if command == "status":
        return
    if command == "stop":
        mode.set_session(SLUG, False, store)
        for job in list(c.queues()):
            c.cancel(job)
        return
    if command == "rollback":
        c.patch("rollback")
        return
    if not mode.read(SLUG, store, Path(mode.PERSONAL_CONFIG).expanduser(),
                     ROOT / "modules" / mode.SOURCE_CONFIG_NAME).enabled:
        raise ValueError("stopped")
    if command == "work":
        work(c, store)
        return
    if command not in ("accept", "confirm") or store.read_json("source.json") != fingerprint():
        raise ValueError("outside reviewed revision")
    proposal = store.read_json("proposal.json")
    if proposal != {"revision": fingerprint(), "change": "compact"} or verdict != fingerprint():
        raise ValueError("missing or stale review")
    if command == "confirm" and c.queues() != {"followup": "reviewer"}:
        raise ValueError("no followup awaiting review")
    if command == "accept" and c.queues().get("followup") == "reviewer":
        return
    for job in SUITES:
        if c.state(job) != "done":
            c.review(job, "reviewer")
    if c.state("followup") not in ("review", "done"):
        attempt = c.claim("followup")
        try:
            task = manifest.load(ROOT / "modules/craft-task")
            expected = {"craft-call", "behavior", "craft-reconcile", "craft-links", "craft-sync"}
            matches = set(task.requires) == expected and len(task.requires) == len(expected)
        except (OSError, ValueError):
            matches = False
        c.finish("followup", attempt, "ok" if matches else "error")
        if not matches:
            raise ValueError("dependency drift")
        return
    if command != "confirm":
        return
    c.confirm()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("work", "status", "accept", "confirm", "stop", "rollback"))
    parser.add_argument("--reviewed")
    args = parser.parse_args()
    os.umask(0o077)
    store = Storage(ROOT.parent / "scratch", SLUG)
    with store.journal_lock("manager.lock"):
        c = Cycle(store.path("ledger.sqlite"))
        try:
            execute(args.command, c, store, args.reviewed)
        finally:
            print(json.dumps({"queues": c.queues(), "proposal": store.read_json("proposal.json")}))
            print(json.dumps(rows(c, store.read_json("source.json") or fingerprint()), ensure_ascii=False))
            print(c.report())
            c.close()


if __name__ == "__main__":
    main()
