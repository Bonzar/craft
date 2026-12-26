"""Trusted manager's local state. No network, dispatch, credentials or task prose."""
import re
import sqlite3
import time
import uuid

LEASE = 600
MAX_ATTEMPTS = 3
STEPS = (("manifest", "worker"), ("manifest", "reviewer"),
         ("followup", "worker"), ("followup", "reviewer"))


def check(condition):
    if not condition:
        raise ValueError("invalid or stale event")


def identifier(value):
    check(isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_./:-]{1,128}", value))


def validate(source):
    revision = source.get("revision") if type(source) is dict else None
    check(isinstance(revision, str) and re.fullmatch("[a-f0-9]{64}", revision))
    check(source == dict(source="system-test", slug="manifest", state="queued", revision=revision))
    return revision


class Manager:
    def __init__(self, path, now=time.time):
        self.now = now
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS run(id INTEGER PRIMARY KEY CHECK(id=1), revision TEXT,
          step INTEGER, stopped INTEGER);
        CREATE TABLE IF NOT EXISTS tickets(nonce TEXT PRIMARY KEY, step INTEGER,
          identity TEXT, deadline REAL, turn TEXT UNIQUE, status TEXT);
        CREATE TABLE IF NOT EXISTS history(seq INTEGER PRIMARY KEY, ts REAL, step INTEGER,
          event TEXT);
        """)

    def close(self):
        self.db.close()

    def _run(self):
        row = self.db.execute("SELECT * FROM run").fetchone()
        check(row is not None)
        return row

    def _log(self, event):
        self.db.execute("INSERT INTO history VALUES(NULL,?,?,?)",
                        (self.now(), self._run()["step"], event))

    def start(self, revision):
        validate(dict(source="system-test", slug="manifest", state="queued", revision=revision))
        with self.db:
            if self.db.execute("INSERT OR IGNORE INTO run VALUES(1,?,0,0)", (revision,)).rowcount:
                self._log("start")
            check(self._run()["revision"] == revision)

    def _render(self):
        run = self._run()
        step = run["step"]
        if run["stopped"]:
            return {"action":"stopped"}
        if step == len(STEPS):
            accepted = self.db.execute(
                "SELECT step,identity,turn FROM tickets WHERE status='ok' ORDER BY step").fetchall()
            if ([r["step"] for r in accepted] != list(range(len(STEPS)))
                    or any(not r["turn"] for r in accepted)
                    or {r["identity"] for r in accepted[::2]} & {r["identity"] for r in accepted[1::2]}
                    or self.db.execute("SELECT 1 FROM tickets WHERE status='active'").fetchone()):
                return {"action":"hold","reason":"incomplete_receipts"}
            return {"action":"done"}
        job, role = STEPS[step]
        rows = self.db.execute("SELECT * FROM tickets WHERE step=? ORDER BY rowid", (step,)).fetchall()
        plan = dict(job=job, role=role, revision=run["revision"], nonce=None)
        if rows and rows[-1]["status"] == "active":
            last = rows[-1]
            return dict(plan, action="wait" if last["deadline"] - LEASE <= self.now() < last["deadline"] else "reconcile",
                        nonce=last["nonce"], identity=last["identity"], turn=last["turn"],
                        deadline=last["deadline"])
        return dict(plan, action="dispatch" if len(rows) < MAX_ATTEMPTS else "failed")

    def next(self):
        with self.db:
            self.db.execute("BEGIN")
            return self._render()

    def reserve(self, identity):
        identifier(identity)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            plan = self._render()
            check(plan["action"] == "dispatch")
            step = self._run()["step"]
            check(not self.db.execute("SELECT 1 FROM tickets WHERE identity=? AND step%2!=?",
                                      (identity, step % 2)).fetchone())
            nonce = uuid.uuid4().hex
            self.db.execute("INSERT INTO tickets VALUES(?,?,?,?,NULL,'active')",
                            (nonce, step, identity, self.now()+LEASE))
            self._log("reserve")
            return self._render()

    def bind(self, nonce, turn):
        identifier(turn)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            plan = self._render()
            check(plan["action"] == "wait" and plan["nonce"] == nonce)
            if plan["turn"] == turn:
                return False
            check(plan["turn"] is None and not self.db.execute(
                "SELECT 1 FROM tickets WHERE turn=?", (turn,)).fetchone())
            self.db.execute("UPDATE tickets SET turn=? WHERE nonce=?", (turn, nonce))
            self._log("bind")
            return True

    def receipt(self, identity, turn, nonce, revision, result):
        """Called only by a trusted observer after matching native completion."""
        identifier(turn)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            run = self._run()
            check(not run["stopped"] and run["revision"] == revision and result in ("ok", "error"))
            row = self.db.execute("SELECT * FROM tickets WHERE nonce=?", (nonce,)).fetchone()
            check(row and identity == row["identity"] and row["turn"] == turn)
            if row["status"] == result:
                return False
            check(row["status"] == "active" and row["step"] == run["step"]
                  and row["deadline"] - LEASE <= self.now() < row["deadline"])
            self.db.execute("UPDATE tickets SET status=? WHERE nonce=?", (result, nonce))
            self._log(result)
            if result == "ok":
                if run["step"] % 2:
                    self._log("taskDone")
                self.db.execute("UPDATE run SET step=step+1")
                if run["step"] == 1:
                    self._log("spawn_followup")
                if run["step"] == 3:
                    self._log("disband")
            return True

    def expire(self, nonce):
        """Only after the manager independently confirms the old attempt ended."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            plan = self._render()
            check(plan["action"] == "reconcile" and plan["nonce"] == nonce)
            self.db.execute("UPDATE tickets SET status='expired' WHERE nonce=?", (nonce,))
            self._log("expire")

    def stop(self):
        with self.db:
            if self.db.execute("UPDATE run SET stopped=1 WHERE stopped=0").rowcount:
                self.db.execute("UPDATE tickets SET status='cancelled' WHERE status='active'")
                self._log("stop")
