"""One read-only dry run for a root-supplied list of admitted team keys."""
import json
import re
import sqlite3
import sys
import time

from manager import ROOT, Storage, check, render, revision
from recovery import Controller


def observe(path, now=time.time):
    if not path.is_file():
        return {"action":"hold","reason":"missing"}
    # No schema bootstrap or write access, even if the ledger is missing or corrupt.
    client = Controller.__new__(Controller)
    client.now = now
    client.db = sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)
    client.db.row_factory = sqlite3.Row
    try:
        plan = render(client)
        if plan["action"] != "stopped" and client._run()["revision"] != revision():
            if plan["action"] == "idle":
                plan["requires_probe"] = True
            else:
                return {"action":"hold","reason":"revision"}
        return plan
    finally:
        client.close()


def tick(keys):
    check(keys)
    result = {}
    for key in sorted(set(keys)):
        check(re.fullmatch(r"system-[a-z0-9-]{1,72}",key))
        store = Storage(ROOT.parent / "scratch","maintenance-"+key)
        try:
            binding = store.read_json("binding.json")
            check(binding and binding["channel"] in ("native","hosted"))
            check(re.fullmatch(r"root(?:/[a-z0-9_-]{1,32}){0,8}",binding["coordinator"]))
            plan = observe(store.path("manager.sqlite"))
            result[key] = dict(plan, coordinator=binding["coordinator"],channel=binding["channel"])
        except (OSError, sqlite3.Error, ValueError, KeyError, TypeError):
            result[key] = {"action":"hold","reason":"unverified"}
    return result


if __name__ == "__main__":
    print(json.dumps(tick(sys.argv[1:])))
