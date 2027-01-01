"""Check the real pinned pre-change reader against a temporary copy journal."""
import hashlib
import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from window_example import Board, T, item, reading, weekly
from lib.channel import window_budget

OLD = "b115aae06896cfa8283bf5e106c523a69d700185ad7084f575bf03fceaadfa34"


def verify(path):
    if hashlib.sha256(path.read_bytes()).hexdigest() != OLD:
        raise ValueError("use the unmodified delivery.py at 90ff832c1f46")
    spec = importlib.util.spec_from_file_location("baseline_delivery", path)
    original = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(original)

    with tempfile.TemporaryDirectory() as tmp:
        board = Board(tmp)
        runner = board.runner()
        first = item()
        board.add(first, more=True, reuse=True)
        args = runner.config, runner.state
        key = first.chat, first.card, first.source
        assert runner.signal("write", reading())[0].status == "started"
        # Finish already-started work before going back. Keep the saved Next.
        board.time = T+240
        board.finish(first)
        frame = reading(board.time, remaining=(4850, 5900))
        assert runner.signal("send", frame)[0].status == "window"
        runner.suspend(True)
        with runner.transaction() as db:
            prior = list(db.iterdump())
        for options, value in ((dict(assign=True), "recorded"), (dict(outcome=True), "accepted")):
            got = original.action(*args, "status", key, board.time, interactive=False,
                                  execute=None, **options)
            assert got == value, got
        with runner.transaction() as db:
            assert list(db.iterdump()) == prior
            assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        # Re-enable only the copy. A stale signal handler stays fenced.
        board.time = T+600
        refreshed = reading(board.time, remaining=(4850, 5900))
        assert board.runner().signal("scheduled", refreshed)[0].status == "suspended"
        board.runner().suspend(False)
        assert runner.signal("scheduled", refreshed)[0].status == "suspended"
        assert board.runner().signal("scheduled", refreshed)[0].status == "started"
        next_job = board.current(first.card)
        board.time += next_job.seconds
        board.finish(next_job)
        record = board.get(first.card)
        assert [x[0] for x in record["starts"]] == ["sum", "double"]
        assert record["result"] == 24
        print("rollback=ok old=recorded/accepted journal=unchanged fenced=yes result=24")


BASE = "90ff832c1f463dbcc7acc390876aac9691bec442"
PREVIOUS = "b1555842224eb7b62b8ec023bba23bc86f94e92c"
FILES = {
    "lib/channel/delivery.py": "7cad93d80a984b66007e703c6272fdb8ba56a0b19ed575141ea2f1a85c0b2e6b",
    "lib/channel/window_budget.py": "ca7a48f99c55c40cd0c0e1b9db627fa9a33f9726f98e8b84a78149242a23563e",
    "lib/channel/window_runner.py": "afaa4657b3a101abc9de2b0625274cb457fa0c76d57e3163775b7ed46ebd01ca",
    "tests/window_example.py": "cd811df1e0cc0638646d11f510f532e111caf205603766c5ce532e76fcbe3e5f",
}


def pinned(revision, name, digest, dest):
    """Use only the local history. Neither check out a branch nor download code."""
    blob = subprocess.check_output(
        ["git", "--no-lazy-fetch", "cat-file", "blob",
         f"{revision}:modules/agent-system/{name}"], cwd=Path(__file__).resolve().parent)
    if hashlib.sha256(blob).hexdigest() != digest:
        raise ValueError(f"unverified {name}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(blob)


def previous(code, root, phase):
    # The pinned fixture and its Proof class run in their own Python process.
    subprocess.run([sys.executable, "-IB", "-c", """
from pathlib import Path
import sys
sys.path.insert(0, str(Path(sys.argv[1]) / 'tests'))
from window_example import Board, T, item, reading, delivery
b = Board(sys.argv[2])
r = b.runner()
job = item()
if sys.argv[3] == 'seed':
    b.add(job, more=True, reuse=True)
    event = dict(verified=(False, True), event=('', 'E'))
    f = reading(announced=(0,T+1200), **event)
    assert r.signal('write', f)[0].status == 'started'
    b.time = T+240
    b.finish(job)
    f = reading(b.time, remaining=(4850, 5900), replaces=(0,T+1200), **event)
    assert r.signal('send', f)[0].status == 'window'
    r.suspend(True)
else:
    b.time = T+600
    assert r.signal('scheduled', reading(b.time))[0].status == 'suspended'
    key = job.chat, job.card, job.source
    assert delivery.action(r.config, r.state, 'status', key, b.time, interactive=False,
                           execute=None, outcome=True) == 'accepted'
""", str(code), str(root), phase], cwd=code, check=True, timeout=20)


def round_trip(code, single):
    with tempfile.TemporaryDirectory() as root:
        if single:
            b = Board(root)
            job = item(cost=(100,))
            b.add(job, more=True, reuse=True)
            assert b.runner().signal("write", weekly())[0].status == "started"
            b.time = T+240
            b.finish(job)
            frame = weekly(b.time, remaining=(5900,))
            assert b.runner().signal("send", frame)[0].status == "window"
            b.runner().suspend(True)
        else:
            previous(code, root, "seed")
        b = Board(root, T+600)
        job = b.current(item().card)
        assert job.step == "double" and b.get(job.card)["result"] == 12
        guard = b.runner()
        with guard.transaction() as db:
            before = list(db.iterdump())
        saved = b.get(job.card)
        previous(code, root, "read-only")
        with guard.transaction() as db:
            assert list(db.iterdump()) == before
            assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert b.get(job.card) == saved
        guard.suspend(False)
        assert guard.signal("write", None)[0].status == "suspended"
        frame = (weekly(b.time, remaining=(5900,)) if single else
                 reading(b.time, remaining=(4850, 5900)))
        outcome = b.runner().signal("write", frame)[0]
        assert outcome.status == "started" and outcome.grant.budget[-1] == 100
        with b.runner().transaction() as db:
            assert window_budget.read(db)["window"]["carry"][-1] == 0
        b.time += 240
        b.finish(job)
        record = b.get(job.card)
        assert record["result"] == 24 and len(record["starts"]) == 2
        print("rollback=ok", "limits=weekly" if single else "limits=dual",
              "previous=suspended journal=unchanged carry=0 result=24 starts=2")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        # Legacy single-reader check for an explicitly supplied pinned file.
        verify(Path(sys.argv[1]))
    else:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            pinned(BASE, "lib/channel/delivery.py", OLD, work / "baseline_delivery.py")
            verify(work / "baseline_delivery.py")
            for name, digest in FILES.items():
                pinned(PREVIOUS, name, digest, work / name)
            for weekly_only in (False, True):
                round_trip(work, weekly_only)
