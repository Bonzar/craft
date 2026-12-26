"""Replay only. No production reader, callbacks or switch."""
import json
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1] / "core")]
import judge
from jarvis import Storage, Trace, events


def baseline(rows):
    return [int(r["module"][-1]) for r in rows if r["delivered"]]


def candidate(rows):
    seen = set()
    for row in rows:
        key = row["module"]
        if row["delivered"] and key not in seen:
            seen.add(key)
            yield int(key[-1])


def replay(batch):
    with TemporaryDirectory(prefix="quality-pair-") as root:
        trace = Trace(Storage(root, "quality-pair"))
        for slot in batch:
            trace.write(event=events.PROMPT, module="probe-" + ("1" if slot == "0" else slot),
                        module_class="ProbeModule", response="silence",
                        mode_enabled=True, mode_source="default",
                        autonomous=False, delivered=slot != "0")
        rows = trace.read()
        if len(rows) != len(batch):
            raise RuntimeError("incomplete trace")
        return tuple(rows)


def main():
    plan = json.loads((HERE / "plan.json").read_text())
    if sys.argv[1:] == ["offline"]:
        mode = "offline"
        cases = plan["cases"]
    elif sys.argv[1:] == ["shadow"]:
        raw = sys.stdin.buffer.read(6)
        if not re.fullmatch(rb"[012]{4}\n", raw):
            return 2
        batch = raw[:4].decode("ascii")
        cases = [(batch, judge.reference(batch))]
        mode = "shadow"
    else:
        return 2
    metrics = {arm: dict(correct=0, duplicates=0) for arm in ("A", "B")}
    for batch, gold in cases:
        if not re.fullmatch("[012]{4}", batch) or judge.reference(batch) != gold:
            raise ValueError("invalid plan")
        rows = replay(batch)
        for arm, variant in (("A", baseline), ("B", candidate)):
            correct, duplicates = judge.score(variant(rows), gold)
            metrics[arm]["correct"] += int(correct)
            metrics[arm]["duplicates"] += duplicates
    winner = judge.verdict(metrics, len(cases))
    print(json.dumps(dict(plan=plan["id"], mode=mode, batches=len(cases),
                          metrics=metrics, descriptive=winner), sort_keys=True))
    return int(winner == "inconclusive")


if __name__ == "__main__":
    sys.exit(main())
