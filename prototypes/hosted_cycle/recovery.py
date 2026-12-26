"""Cold-start reconciliation of one operation. Authority stays with the external observer."""
from hosted import Manager, MAX_ATTEMPTS, check, identifier

HOLD = ("parked", "approval", "cancelled", "committed", "unknown")
RETRY = ("failed", "timeout", "lost")


class Controller(Manager):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.db.executescript("""
          CREATE TABLE IF NOT EXISTS handoff(
            nonce TEXT, event TEXT, stamp REAL, route TEXT, PRIMARY KEY(nonce,event));
          CREATE TRIGGER IF NOT EXISTS keep_handoff BEFORE DELETE ON handoff
            BEGIN SELECT RAISE(ABORT,'immutable'); END;
          CREATE TRIGGER IF NOT EXISTS preserve_handoff BEFORE UPDATE ON handoff
            BEGIN SELECT RAISE(ABORT,'immutable'); END;
        """)

    def _note(self, nonce, event, route=""):
        self.db.execute("INSERT INTO handoff VALUES(?,?,?,?)", (nonce,event,self.now(),route))
        self._log(event)

    def _render(self):
        plan = super()._render()
        if plan["action"] in ("done","stopped","hold"):
            return plan
        rows = self.db.execute("SELECT * FROM tickets WHERE step=? ORDER BY rowid",
                               (self._run()["step"],)).fetchall()
        if not rows:
            return plan
        last = rows[-1]
        notes = {r["event"]:r for r in self.db.execute(
            "SELECT * FROM handoff WHERE nonce=?", (last["nonce"],))}
        for event in HOLD:
            if event in notes:
                return dict(action="hold", reason=event)
        if last["status"] == "active":
            return dict(plan, accepted="ack" in notes)
        if "retry" not in notes:
            return dict(plan, action="reconcile", nonce=last["nonce"], identity=last["identity"],
                        turn=last["turn"])
        if len(rows) >= MAX_ATTEMPTS:
            return dict(action="escalate", reason="attempts")
        retry = notes["retry"]
        due = retry["stamp"] + 30 * 2 ** (len(rows)-1)
        return dict(plan, action="backoff" if self.now() < due else "dispatch",
                    after=due, route=retry["route"], previous=last["identity"])

    def reserve(self, identity):
        # The trusted controller must serialize dispatch and callbacks per resource.
        plan = self.next()
        if "route" in plan:
            check((identity == plan["previous"]) == (plan["route"] == "resume"))
        return super().reserve(identity)

    def ack(self, identity, turn, nonce):
        identifier(turn)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            plan = self._render()
            check(plan["action"] == "wait" and plan["identity"] == identity
                  and plan["turn"] == turn and plan["nonce"] == nonce)
            if not plan["accepted"]:
                self._note(nonce,"ack")

    def receipt(self, identity, turn, nonce, revision, result):
        if result == "ok":
            check(self.db.execute("SELECT 1 FROM handoff WHERE nonce=? AND event='ack'",
                                  (nonce,)).fetchone())
        return super().receipt(identity,turn,nonce,revision,result)

    def expire(self, nonce):
        raise ValueError("terminal evidence required")

    def reconcile(self, *, nonce, identity, turn, terminal, effects, open_job, context_ok):
        """Observer verifies the native terminal event, ledger and write audit before calling."""
        check(type(open_job) is bool and type(context_ok) is bool)
        check(terminal in RETRY + HOLD and effects in ("none","committed","unknown"))
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            plan = self._render()
            check(plan["action"] in ("wait", "reconcile") and nonce == plan["nonce"]
                  and identity == plan["identity"] and turn == plan["turn"])
            if terminal == "lost":
                check(plan["action"] == "reconcile")
            self.db.execute("UPDATE tickets SET status='fenced' WHERE nonce=? AND status='active'",
                            (nonce,))
            if terminal in HOLD:
                self._note(nonce, terminal)
            elif effects != "none" or not open_job:
                self._note(nonce, effects if effects != "none" else "committed")
            else:
                self._log(terminal)
                self._note(nonce,"retry","resume" if context_ok else "replace")
