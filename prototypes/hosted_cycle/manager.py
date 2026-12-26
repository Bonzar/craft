"""Source-only CLI. Callback helpers are internal to the control runtime."""
import argparse
import hashlib
import json
import re
from pathlib import Path
import sys

from hosted import check

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "core"))
from jarvis.storage import Storage

TASKS = {"manifest": "Validate modules/*/module.toml with jarvis.manifest and run tests.test_manifest",
         "followup": "Verify the five declared dependencies of craft-task"}
EXPECTED = "craft-call,behavior,craft-reconcile,craft-links,craft-sync"


def revision():
    digest = hashlib.sha256()
    for name in ("modules/craft-task/module.toml", "core/jarvis/manifest.py",
                 "tests/test_manifest.py", "prototypes/hosted_cycle/hosted.py",
                 "prototypes/hosted_cycle/control.py", "prototypes/hosted_cycle/manager.py", "prototypes/hosted_cycle/recovery.py", "prototypes/hosted_cycle/source.schema.json"):
        digest.update(name.encode() + b"\0" + (ROOT / name).read_bytes())
    for path in sorted((ROOT / "modules").glob("*/module.toml")):
        digest.update(path.parent.name.encode() + b"\0" + path.read_bytes())
    return digest.hexdigest()


def source():
    return dict(source="system-test", slug="manifest", state="queued", revision=revision())


def callback(manager, channel, observer, reply):
    """Never interpret an agent's own text as sender identity, turn ID or status."""
    check(type(reply) is dict and set(reply) == {"nonce", "revision", "result"})
    check(reply["revision"] == revision())
    if channel == "native":
        check(set(observer) == {"sender", "type"} and observer["type"] == "FINAL_ANSWER")
        identity = observer["sender"]
        turn = "native:" + reply["nonce"]  # local correlation key only
    else:
        check(channel == "hosted" and set(observer) == {"threadId","turnId","method","status"})
        check(observer["method"] == "turn/completed" and observer["status"] == "completed")
        identity, turn = observer["threadId"], observer["turnId"]
        check(not turn.startswith("native:"))
    return manager.receipt(identity, turn, reply["nonce"], reply["revision"], reply["result"])


def render(manager):
    plan = manager.next()
    if plan["action"] in ("dispatch", "wait"):
        plan["task"] = TASKS[plan["job"]]
        if plan["job"] == "followup":
            plan["expected"] = EXPECTED
        if plan["role"] == "reviewer":
            plan["task"] = "Independently repeat and review. " + plan["task"]
    if plan["action"] == "done":
        return {"action":"idle","local":"taskDone"}
    if plan["action"] == "dispatch":
        plan["scope"] = "read-only module validation"
        plan["criteria"] = ("unique slugs and passing manifest suite" if plan["job"] == "manifest"
                            else "five exact dependencies resolving once each")
    return plan


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("channel", choices=("native", "hosted"))
    parser.add_argument("command", choices=("source", "init", "next", "reserve", "bind",
                                            "receipt", "ack", "reconcile", "stop", "events"))
    parser.add_argument("--team", required=True)
    parser.add_argument("--coordinator", required=True)
    parser.add_argument("--actor", help="reserved compatibility argument, no authority")
    args = parser.parse_args()
    check(re.fullmatch(r"system-[a-z0-9-]{1,72}", args.team))
    check(re.fullmatch(r"root(?:/[a-z0-9_-]{1,32}){0,8}", args.coordinator))
    cmd = args.command
    if cmd == "source":
        print(json.dumps(source()))
        return
    # No platform gateway is installed. Never open a ledger on behalf of argv.
    raise SystemExit("hold: trusted control gateway unavailable")


if __name__ == "__main__":
    main()
