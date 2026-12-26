"""Local TEST ledger. No task text, tool calls, shell commands or credentials."""
import json
import sqlite3
import time
from contextlib import contextmanager

LEASE = 60
LIMIT = 3
JOBS = ("demo", "parser", "storage", "manifest")
TERMINAL = ("done", "failed", "cancelled")


class Cycle:
    def __init__(self, path, now=time.time):
        self.now = now
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS jobs(
              name TEXT PRIMARY KEY, state TEXT, attempt INTEGER, deadline REAL);
            CREATE TABLE IF NOT EXISTS events(
              seq INTEGER PRIMARY KEY, ts REAL, job TEXT, role TEXT,
              action TEXT, state TEXT, attempt INTEGER);
            CREATE TABLE IF NOT EXISTS reports(
              job TEXT PRIMARY KEY, format TEXT);
        """)

    def close(self):
        self.db.close()

    @contextmanager
    def _transaction(self):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            yield

    def _job(self, name):
        row = self.db.execute("SELECT * FROM jobs WHERE name=?", (name,)).fetchone()
        if row is None:
            raise ValueError("unknown job")
        return row

    def state(self, name):
        return self._job(name)["state"]

    def _event(self, name, role, action):
        job = self._job(name)
        self.db.execute("INSERT INTO events VALUES(NULL,?,?,?,?,?,?)",
                        (self.now(), name, role, action, job["state"], job["attempt"]))

    def _move(self, name, state, role, action):
        self.db.execute("UPDATE jobs SET state=?, deadline=NULL WHERE name=?", (state, name))
        self._event(name, role, action)
        if state in TERMINAL:
            self._event(name, "manager", "disband")

    def open(self, name):
        if name not in JOBS:
            raise ValueError("outside TEST")
        with self._transaction():
            added = self.db.execute("INSERT OR IGNORE INTO jobs VALUES(?, 'ready',0,NULL)",
                                    (name,)).rowcount
            if added:
                self._event(name, "manager", "open")
            return bool(added)

    def claim(self, name):
        with self._transaction():
            job = self._job(name)
            if job["state"] == "running" and job["deadline"] <= self.now():
                self._move(name, "failed" if job["attempt"] >= LIMIT else "ready",
                           "manager", "timeout")
            if self.state(name) == "ready":
                self.db.execute("""UPDATE jobs SET attempt=attempt+1, state='running',
                                   deadline=? WHERE name=?""", (self.now()+LEASE, name))
                self._event(name, "worker", "claim")
                return job["attempt"] + 1
        raise ValueError("unavailable")

    def finish(self, name, attempt, result):
        with self._transaction():
            job = self._job(name)
            if (job["state"] != "running" or attempt != job["attempt"]
                    or job["deadline"] <= self.now()):
                raise ValueError("stale lease")
            choices = {"ok": "review", "external": "waiting",
                       "error": "ready" if attempt < LIMIT else "failed"}
            if result not in choices:
                raise ValueError("outside scope")
            self._move(name, choices[result], "worker", result)

    def review(self, name, role):
        # Trusted manager records the Codex review. Role labels are not authentication.
        with self._transaction():
            if role != "reviewer" or self.state(name) != "review":
                raise ValueError("review required")
            self._move(name, "done", role, "accept")
            if name == "manifest":
                self.db.execute("INSERT INTO jobs VALUES('followup','ready',0,NULL)")
                self._event("followup", "manager", "spawn")
                self._event("followup", "manager", "craft_unbound")

    def cancel(self, name):
        with self._transaction():
            if self.state(name) in TERMINAL:
                raise ValueError("already closed")
            self._move(name, "cancelled", "manager", "stop")

    def events(self):
        return [dict(row) for row in self.db.execute("SELECT * FROM events ORDER BY seq")]

    def queues(self):
        roles = {"review": "reviewer", "ready": "worker", "running": "worker",
                 "blocked": "manager", "waiting": "manager"}
        return {row["name"]: roles[row["state"]] for row in
                self.db.execute("SELECT * FROM jobs") if row["state"] in roles}

    def report(self):
        compact = self.db.execute("SELECT 1 FROM reports WHERE job='demo' AND format='compact'").fetchone()
        return json.dumps(self.events(), separators=(",", ":") if compact else None)

    def confirm(self):
        """Accept the followup and verify/apply its TEST change atomically."""
        with self._transaction():
            if self.queues() != {"followup": "reviewer"}:
                raise ValueError("followup review required")
            self._move("followup", "done", "reviewer", "accept")
            self._patch("apply")

    def patch(self, action):
        """Only change the synthetic run's JSON whitespace, never source or policy."""
        with self._transaction():
            self._patch(action)

    def _patch(self, action):
        if action == "apply" and self.state("demo") == "done":
            if self.db.execute("SELECT 1 FROM reports WHERE job='demo'").fetchone():
                raise ValueError("already attempted")
            before = self.report()
            self.db.execute("INSERT INTO reports VALUES('demo','compact')")
            after = self.report()
            if len(after) >= len(before) or json.loads(after) != json.loads(before):
                raise ValueError("verification failed")
        elif action == "rollback":
            if not self.db.execute("""UPDATE reports SET format='original'
                                      WHERE job='demo' AND format='compact'""").rowcount:
                raise ValueError("no active patch")
        else:
            raise ValueError("outside scope")
        self._event("demo", "manager", action)
