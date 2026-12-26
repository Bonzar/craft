"""Local module-health inbox. No external signal input or worker dispatch."""
import argparse
import hashlib
import json
import re
import subprocess
import sys

from hosted import check
from manager import ROOT, EXPECTED, revision, source
from jarvis import manifest
from jarvis.storage import Storage, PERSISTENT
from watchdog import tick

PROBES = {
    "manifest_errors": ("failure", "tests.test_manifest",
                        "Reproduce the failing assertion and independently confirm a passing manifest suite"),
    "dependency_mismatch": ("regression", "craft-task.requires",
                            "Verify unique module slugs and all five exact, resolvable craft-task dependencies"),
}
QUEUE = "decisions.json"
LOCK = "decisions.lock"


def storage():
    return Storage(ROOT.parent / "scratch" / "maintenance-intake", "manager")


def identity(signal):
    # Observations are evidence volume, never a new issue.
    origin = PROBES[signal["metric"]][1]
    fingerprint = hashlib.sha256((signal["kind"] + "/" + signal["metric"]).encode()).hexdigest()
    return ":".join((origin, fingerprint, signal["evidence"]))


def triage(status, signals, assigned):
    if any(item["action"] != "idle" for item in status.values()):
        return {"action":"inspect","teams":status}
    for signal in signals:
        check(type(signal) is dict and set(signal) == {"kind","metric","observations","evidence"})
        check(signal["kind"] in ("failure","regression","repeat","opportunity"))
        check(signal["metric"] in PROBES)
        check(type(signal["observations"]) is int and signal["observations"] > 0)
        check(signal["evidence"] == revision())
        if signal["kind"] in ("repeat","opportunity") and signal["observations"] < 2:
            continue
        key = identity(signal)
        if key in assigned or signal["evidence"] in assigned:
            continue
        candidate = source()
        check(candidate["revision"] == signal["evidence"])
        return dict(action="triage", owner="root/maintenance", hypothesis=signal["metric"],
                    verify=PROBES[signal["metric"]][2], id=key,
                    signal=signal, candidate=candidate)
    return {"action":"idle","reason":"no_actionable_signal"}


def dependency_mismatch():
    modules = [manifest.load(path.parent) for path in (ROOT/"modules").glob("*/module.toml")]
    names = [item.slug for item in modules]
    if len(set(names)) != len(names) or "craft-task" not in names:
        return True
    requires = modules[names.index("craft-task")].requires
    return sorted(requires) != sorted(EXPECTED.split(",")) or not set(requires) <= set(names)


# Only locally executed probes establish provenance. Never parse task prose or stderr.
SUITE = """
import json, unittest
suite = unittest.defaultTestLoader.loadTestsFromName("tests.test_manifest")
result = unittest.TestResult()
suite.run(result)
print(json.dumps([result.testsRun, len(result.failures), len(result.errors),
                  len(result.skipped), len(result.unexpectedSuccesses)]))
"""


def probe(before):
    mismatch = dependency_mismatch()
    run = subprocess.run([sys.executable, "-B", "-c", SUITE], cwd=ROOT,
                         capture_output=True, timeout=40, check=True)
    counts = json.loads(run.stdout)
    check(type(counts) is list and len(counts) == 5 and
          all(type(n) is int and n >= 0 for n in counts))
    total, failed, errors, skipped, unexpected = counts
    check(total > 0 and failed <= total and not (errors or skipped or unexpected))
    return [dict(kind=PROBES[metric][0], metric=metric, observations=1, evidence=before)
            for metric, present in (("manifest_errors", failed), ("dependency_mismatch", mismatch))
            if present]


def read_queue(store):
    path = store.path(QUEUE, PERSISTENT)
    try:
        path.stat()
    except FileNotFoundError:
        return {}
    records = store.read_json(QUEUE, PERSISTENT)
    check(type(records) is dict)
    for key, record in records.items():
        check(record["state"] in ("queued", "claimed", "acked"))
        task = record["task"]
        signal = task["signal"]
        check(type(signal) is dict and set(signal) == {"kind", "metric", "observations", "evidence"})
        check(type(signal["observations"]) is int and signal["observations"] == 1)
        check(re.fullmatch("[a-f0-9]{64}", signal["evidence"]))
        check(key == task["id"] == identity(signal))
        check(signal["kind"] == PROBES[signal["metric"]][0])
        check(task["candidate"] == dict(source="system-test", slug="manifest",
                                        state="queued", revision=signal["evidence"]))
        check(task == dict(action="triage", owner="root/maintenance", id=key,
                           hypothesis=signal["metric"], verify=PROBES[signal["metric"]][2],
                           signal=signal, candidate=task["candidate"]))
        if record["state"] == "queued":
            check(set(record) == {"state", "task"})
        else:
            check(set(record) == {"state", "task", "claim"})
            check(re.fullmatch("[a-f0-9]{32}", record["claim"]))
    return records


def transition(key, token, *, ack=False):
    """Consumer supplies a stable random claim ID before first try. Retry with the same ID."""
    check(re.fullmatch("[a-f0-9]{32}", token))
    store = storage()
    with store.journal_lock(LOCK, PERSISTENT):
        records = read_queue(store)
        check(key in records)
        record = records[key]
        if record["state"] == "queued":
            check(not ack)
            record.update(state="claimed", claim=token)
        else:
            check(record["claim"] == token)
            if ack:
                record["state"] = "acked"
        store.write_json(QUEUE, records, PERSISTENT)
        if record["state"] == "claimed":
            return record["task"]
        return {"action":"acked", "id":key}


def discover(keys):
    check(isinstance(keys, (list, tuple)))
    status = tick(keys) if keys else {}
    if any(item["action"] != "idle" for item in status.values()):
        return {"action":"inspect","teams":status}
    try:
        before = revision()
        signals = probe(before)
        store = storage()
        with store.journal_lock(LOCK, PERSISTENT):
            records = read_queue(store)
            check(revision() == before)
            task = triage(status, signals, records)
            if task["action"] == "triage":
                # Publication and deduplication are the same atomic replacement.
                records[task["id"]] = dict(state="queued", task=task)
                store.write_json(QUEUE, records, PERSISTENT)
            return task
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return {"action":"hold","reason":"probe_or_queue_unavailable"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("team",nargs="*")
    print(json.dumps(discover(parser.parse_args().team)))
