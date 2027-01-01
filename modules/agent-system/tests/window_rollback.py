"""Check the real pinned pre-change reader against a temporary copy journal."""
import hashlib
import importlib.util
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from window_example import Board, T, item, reading

OLD = "b115aae06896cfa8283bf5e106c523a69d700185ad7084f575bf03fceaadfa34"


def verify(path):
    if hashlib.sha256(path.read_bytes()).hexdigest() != OLD:
        raise ValueError("use the unmodified delivery.py at abecfde66da0")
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


if __name__ == "__main__":
    verify(Path(sys.argv[1]))
