"""Submit a work message to an existing chat. No timer or server."""
import argparse
from contextlib import closing, ExitStack
from datetime import datetime
import fcntl
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import sqlite3
import subprocess
import sys
import time
import warnings
import zipfile

IDENT = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
CRAFT_ID = re.compile(IDENT.pattern, re.ASCII | re.IGNORECASE)
CODEX = "/usr/local/bin/codex"
NOTICE_DELAY = 600


class NotSubmitted(Exception):
    """A recognized local or Cloud preflight refusal, before any turn."""


class SubmissionUncertain(OSError):
    """Recheck the current assignment before retrying the same message."""

    def __init__(self, phase="unknown"):
        super().__init__()
        self.phase = phase


class StartedWithoutResult(SubmissionUncertain):
    """Cloud started this turn, but the client exited with an error."""


BUSY_LINE = b"Error: remote thread already has an active turn\n"
# Hints are not receipts. Never copy CLI output into an exception, the
# progress pipe or the database. Missing or unrecognized bytes stay unknown.
PHASE_CODES = {"quiet": b"Q", "active": b"H", "opened": b"T"}


def launch_evidence(proc, target, refusals, accepted=None):
    """Drain both pipes. Inspect only the CLI preamble and a bounded stderr tail."""
    # Codex 0.180.0 exec/src/lib.rs::should_process_notification checks both
    # the thread and admitted turn IDs before emitting turn.started. Later
    # events may contain arbitrary conversation text.
    header = b'{"type":"thread.started","thread_id":"' + target.encode("ascii") + b'"}\n'
    start = header + b'{"type":"turn.started"}\n'
    out, err = bytearray(), bytearray()
    busy_tail = b"\n" + BUSY_LINE
    err_limit = max(len(busy_tail), max(map(len, refusals)) + 1)
    with selectors.DefaultSelector() as streams:
        streams.register(proc.stdout, selectors.EVENT_READ, out)
        streams.register(proc.stderr, selectors.EVENT_READ, err)
        while streams.get_map():
            for key, _ in streams.select():
                chunk = os.read(key.fd, 65536)
                if not chunk:
                    streams.unregister(key.fd)
                    continue
                if key.data is out:
                    out.extend(chunk[:len(start) - len(out)])
                elif not out:
                    # A tail longer than every exact refusal cannot itself
                    # become a refusal even after an arbitrarily long warning.
                    err.extend(chunk[-err_limit:])
                    del err[:-err_limit]
                if accepted is not None and out == start:
                    accepted()
                    accepted = None
    phase = "unknown"
    if out.startswith(header):
        phase = "opened"
    elif not out:
        phase = "active" if err.endswith(busy_tail) else "quiet"
    return out == start, refusals.get(bytes(err)) if not out else None, phase


def pin_activation(resources):
    """Keep the installed link itself alive, without blocking a rollout."""
    active = Path.home() / ".local/bin/company-handover"
    # The installer replaces the link even when restoring identical bytes.
    # Keeping the old link open prevents inode reuse while the user types.
    if hasattr(os, "O_PATH"):  # Linux relay
        flags = os.O_PATH | os.O_NOFOLLOW
    elif hasattr(os, "O_SYMLINK"):  # macOS
        flags = os.O_SYMLINK
    else:
        raise PermissionError("cannot pin the installed link")
    fd = os.open(active, flags)
    resources.callback(os.close, fd)
    return os.fstat(fd)


def current_release(resources, package, activation):
    """Serialize the actual launch with the switch of the installed client."""
    home = Path.home() / ".local"
    root = home / "share/company-handover"
    active = home / "bin/company-handover"
    try:
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        resources.callback(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_SH)
        return (package.parent == root and active.is_symlink()
                and os.path.samestat(activation, active.lstat())
                and active.resolve(strict=True) == package)
    except (OSError, RuntimeError):
        return False


def submit(target, body, *, started=None, accepted=None):
    """Resume one admitted thread. No transcript, prompt file or shell."""
    # The operator's home on the relay is not a checkout. The only workspace
    # is the existing Cloud thread. Never start a local task or grant trust.
    args = [CODEX, "exec", "--skip-git-repo-check", "resume", "--cloud",
            "--json", identifier(target), "-"]
    data = body.encode("utf-8")
    if not 0 < len(data) <= 4096:
        raise ValueError("invalid message size")
    # In CLI 0.180.0 these exact errors precede thread.started and turn/start.
    # Only an exact stderr refusal with no stdout releases the reservation.
    refusals = {
        BUSY_LINE: "busy",
        b"Error: Not inside a trusted directory and --skip-git-repo-check was not specified.\n":
            "unavailable",
    }
    with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE) as proc:
        with proc.stdin:
            proc.stdin.write(data)
        if started is not None:
            started(proc)
        turn_started, refusal, phase = launch_evidence(proc, target, refusals, accepted)
        code = proc.wait()
    if code == 1 and refusal:
        raise NotSubmitted(refusal)
    if code and turn_started:
        raise StartedWithoutResult()
    # A clean process exit alone says nothing about which turn ran. An
    # interrupted event stream (even with code zero) must remain retryable.
    if not turn_started:
        raise SubmissionUncertain("quiet" if phase == "active" and code != 1 else phase)
    return "accepted"


def dispatch(target, body, started):
    """Return at Cloud admission so the recipient can call the sender back.

    The native CLI streams the entire remote turn. Its one-shot reader must
    keep consuming both pipes until exit. It cannot queue or retry any work.
    Only single-byte progress codes travel back to the interactive process.
    """
    read_fd, signal_fd = os.pipe()
    try:
        child = os.fork()
    except OSError:
        os.close(read_fd)
        os.close(signal_fd)
        raise
    if child == 0:
        try:
            os.setsid()
            os.close(read_fd)
            with open(os.devnull, "r+b", buffering=0) as null:
                for fd in (0, 1, 2):
                    os.dup2(null.fileno(), fd)

            def notify(code):
                try:
                    os.write(signal_fd, code)
                except BrokenPipeError:
                    pass  # Caller already returned. Still drain and reap CLI.

            def launched(proc):
                # Pin the approved installation until the prompt has gone
                # to the CLI, even if the SSH caller disconnects mid-launch.
                # Keep only the progress pipe and this invocation's CLI pipes.
                first = 3
                for fd in sorted((signal_fd, proc.stdout.fileno(), proc.stderr.fileno())):
                    os.closerange(first, fd)
                    first = fd + 1
                os.closerange(first, os.sysconf("SC_OPEN_MAX"))
                notify(b"S")

            try:
                submit(target, body, started=launched, accepted=lambda: notify(b"A"))
            except NotSubmitted as exc:
                notify(b"B" if str(exc) == "busy" else b"U")
            except FileNotFoundError:
                notify(b"F")
            except PermissionError:
                notify(b"D")
            except SubmissionUncertain as exc:
                notify(PHASE_CODES.get(exc.phase, b"?"))
            except OSError:
                notify(b"?")
        finally:
            os._exit(0)
    os.close(signal_fd)
    with os.fdopen(read_fd, "rb", buffering=0) as stream:
        event = stream.read(1)
        if event == b"S":
            started()
            event = stream.read(1)
        if event == b"A":
            return "accepted"
    os.waitpid(child, 0)
    if event == b"B":
        raise NotSubmitted("busy")
    if event == b"U":
        raise NotSubmitted("unavailable")
    if event == b"F":
        raise FileNotFoundError()
    if event == b"D":
        raise PermissionError()
    phase = next((name for name, signal in PHASE_CODES.items() if signal == event), "unknown")
    raise SubmissionUncertain(phase)


def revision_id(value):
    """Opaque Craft modification stamp. Never compare clocks on different machines."""
    if not isinstance(value, str) or not re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
            r"(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})", value):
        raise ValueError("expected a Craft modification timestamp")
    datetime.fromisoformat(value.replace("Z", "+00:00"))
    return value


def identifier(value):
    if not isinstance(value, str) or not IDENT.fullmatch(value):
        raise ValueError("invalid reference")
    return value


def craft_id(value):
    # The Craft editor and the connector can issue different case forms.
    # Craft lookups are exact. Never rewrite a block address for a link or key.
    if not isinstance(value, str) or not CRAFT_ID.fullmatch(value):
        raise ValueError("invalid Craft reference")
    return value


def validate(config):
    craft_id(config["space"])
    if set(config) - {"space", "guide", "board", "contacts", "workguide",
                      "inbox", "intake", "channels", "consult", "staff", "hr"}:
        raise ValueError("unexpected directory field")
    pages = [craft_id(config[k]).lower() for k in ("guide", "board", "contacts")]
    pages.extend(craft_id(config[k]).lower() for k in ("workguide", "inbox", "staff") if k in config)
    if len(set(pages)) != len(pages):
        raise ValueError("ambiguous service page")
    # This is a transport permission, never a role lookup. Several people
    # can hold the same job. Their assignment lives on the Craft work item.
    channels = config.get("channels")
    if not isinstance(channels, list) or not channels:
        raise ValueError("empty or invalid directory")
    for thread in channels:
        identifier(thread)
    if len(set(channels)) != len(channels):
        raise ValueError("ambiguous directory")
    if "consult" in config:
        limited = config["consult"]
        if not isinstance(limited, dict) or not limited:
            raise ValueError("invalid limited directory")
        for thread, manager in limited.items():
            if identifier(thread) in channels or identifier(manager) not in channels:
                raise ValueError("ambiguous contact permission")
    if "inbox" in config or "intake" in config:
        if "inbox" not in config or identifier(config.get("intake")) not in channels:
            raise ValueError("unregistered intake desk")
    if "hr" in config or "staff" in config:
        if "staff" not in config or identifier(config.get("hr")) not in channels or not config.get("workguide"):
            raise ValueError("HR or employee guide unavailable")
    return config


def all_contacts(config):
    return set(config["channels"]).union(config.get("consult", ()))


def message(config, target, card, source, note=None, *, question=False, consult=False, clarify=False):
    # Board and task can live in different Craft documents. Address the block
    # in its space, without assuming it belongs to the board's document.
    base = "craftdocs://open?spaceId=" + config["space"] + "&blockId="
    link = lambda label, ref: "[" + label + "](" + base + craft_id(ref) + ")"
    if consult or clarify:
        purpose = ('Это уточнение по уже принятому делу. Проверь, что оба участника ведут это дело '
                   'и что работа, срок и полномочия остались прежними. Новых согласий здесь не давай.'
                   if clarify else
                   'Вопрос о готовности вправе задать только твой нынешний руководитель. '
                   'Сверь обе карточки сотрудников, работу, срок и полномочия. Ответь только за себя.')
        return (f'{link("Вопрос в исходном деле", source)}. {purpose} '
                'Сверь адресата, подпись, версию и прежний результат. '
                'При сомнении проверь авторство независимо по справочнику. '
                'Если подтвердить условия нельзя, оставь вопрос открытым. '
                'Ответ по существу оставь один раз в том же деле со ссылкой на вопрос. '
                'Не начинай работу и не меняй назначения.')
    # Answering a question does not, by itself, put work in anyone's queue.
    commitment = "Если поручаешь работу коллеге, поставь её в его очередь и напиши ему. "
    if question:
        # A follow-up in an owned conversation is not a new assignment.
        return (f'В {link("обращении", card)} остался {link("вопрос", source)}. '
                f'Сверь прежние ответы. {commitment}Здесь свяжи ответ с вопросом.')
    # A hand-off should be possible without the recipient's earlier chat.
    # One link gives both the workflow and the employee directory.
    contact = (link("Как передать дело", config["workguide"]) if "workguide" in config
               else link("Контакты", config["contacts"]))
    if card == config.get("staff"):
        if note is not None or target != config["hr"]:
            raise ValueError("only personnel intake may use this channel")
        return (f'В {link("«Сотрудниках»", card)} новая {link("карточка", source)}. '
                'Сверь действующее оформление и сам рабочий чат. Повторно его не открывай. '
                'Проверь основание для найма и запас по лимитам. '
                f'{link("Приём на работу", config["workguide"])}')
    if card == config.get("inbox"):
        if note is not None:
            raise ValueError("the original request stays in the inbox")
        return (f'Во {link("«Входящих»", card)} открой {link("обращение", source)}. '
                'Сверь сделанное, укажи ответственного в его карточке. '
                f'{commitment}Итог оставь здесь, дай ссылку на задачу, если она есть. '
                + contact)
    # The sender cannot see a reply typed only in the recipient's session.
    # Link the place for the outcome, including on later revisions, without
    # forwarding a private response or asking for a separate receipt.
    # Identical links can also mean "continue". Only the assignee can
    # establish whether this is new work. The owner may have heard the
    # conclusion from someone else even if this sender never sent it.
    destination = f'Итог или причину задержки оставь в {link("рабочей карточке", card)}.'
    # Keep the colleague's question and its links separate from the guide.
    guidance = (
        'Сверь назначение и версию. Перед действием проверь сам результат по этому делу и версии, '
        'даже если запись о нём пропала. Готовое не повторяй. При сомнении сначала выясни исход. '
        'Если ты исполнитель и дело ещё не начато, отметь начало. '
        'Если нужно решение владельца, сразу передай ему новый вывод '
        'со ссылкой и поясни, что это меняет. '
        'Перед паузой проверь свои назначения в «К действию». '
        'Продолжи ближайшее доступное дело по приоритету.')
    if note is not None:
        # A colleague writes their own question in the terminal. The shell never
        # parses it. Links come only from the checked workspace coordinates.
        if (not isinstance(note, str) or not note.strip() or len(note) > 500 or
                not note.isprintable() or note.lstrip().startswith(("-", "/")) or
                re.search(r"://|www\.|[<>\[\]]", note, re.I)):
            raise ValueError("expected a short plain-text message without links")
        request = note.strip() + " "
        if card != source:
            request += link("Материал", source) + " "
    elif card != source:
        request = f'Посмотри {link("материал", source)}. '
    else:
        request = ""
    return f'{request}{destination}\n\n{contact} · {guidance}'


def claim_chat(resources, state, target):
    """Only one Cloud turn from this relay can use a given chat at a time."""
    return claim_lock(resources, state, "posting-", target, fcntl.LOCK_EX)


def claim_route(resources, state, card, *, exclusive):
    """An assignment cannot overtake an earlier launch on this work item.

    Different discussions can run together. There is no global mutex and
    no open transaction while waiting for the native client's admission.
    """
    mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
    return claim_lock(resources, state, "routing-", card, mode)


def claim_lock(resources, state, prefix, item, mode):
    name = prefix + hashlib.sha256(item.encode("ascii")).hexdigest()
    # The file has no contents. A kernel lock disappears on exit, including a
    # crash. Never unlink a live lock file: another process could open a new inode.
    flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(state / name, flags, 0o600)
    resources.callback(os.close, fd)
    try:
        fcntl.flock(fd, mode | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def assignment_epoch(db, card):
    row = db.execute("SELECT epoch FROM assignment_epoch WHERE card=?", (card,)).fetchone()
    return row[0] if row else 0


def route_snapshot(epoch, key, revision, owner, recorded, repeat, *, mode="review-v2"):
    """An optimistic concurrency check, not an access credential.

    A recorded route may only retire obsolete work. It cannot attach an
    owner to a previous attempt or be used for a new submission.
    """
    parts = [mode, epoch, key, revision, owner, recorded, repeat]
    digest = hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()
    return f"{epoch}.{digest}"


def advance_epoch(db, card):
    db.execute("DELETE FROM review_return WHERE card=?", (card,))
    db.execute("""INSERT INTO assignment_epoch VALUES(?,1)
        ON CONFLICT(card) DO UPDATE SET epoch=epoch+1""", (card,))


def remember_return(db, card, owner):
    """The current review_target and epoch identify the exact return."""
    db.execute("INSERT OR REPLACE INTO review_return VALUES(?,?,?)",
               (card, assignment_epoch(db, card), owner))


def note_assignment(db, card, worker, review_source, revision, owner, *, observe,
                    source=None, continued_review=False):
    """Separate confirmed routing from reservations, under BEGIN IMMEDIATE."""
    current = db.execute("""SELECT source, worker, revision, owner
        FROM review_target WHERE card=?""", (card,)).fetchone()
    same = current is not None and current[:3] == (review_source, worker, revision)
    if same and not (owner and current[3] and current[3] != owner):
        if not observe:
            advance_epoch(db, card)
        return  # Preserve an existing warning. Never backfill a missing one.
    if current and not same:
        # Stamps are opaque. A replay of a superseded stamp is not a change.
        db.execute("INSERT OR IGNORE INTO retired_review VALUES(?,?,?,?)",
                   (card, *current[:3]))
    advance_epoch(db, card)
    if (continued_review and current and owner is not None and
            current[:2] == (review_source, worker) and current[3] == owner):
        # A confirmed edit changes the fence, not the start of the review.
        # Keep the original, verified owner and uncertainty even on a busy
        # launch. Never carry that evidence to another person or result.
        db.execute("UPDATE review_target SET revision=? WHERE card=?", (revision, card))
        return
    # A return is a new assignment with its own decision link, even when
    # there is no optional notice owner. Unlabelled material cannot assign.
    if review_source is None:
        active = db.execute("""SELECT status FROM worker_route
            WHERE card=? AND worker=? AND source=?""", (card, worker, source)).fetchone()
        if active:
            db.execute("""UPDATE worker_route SET status='active'
                WHERE card=? AND worker=? AND source=?""", (card, worker, source))
            return
    db.execute("UPDATE worker_route SET status='retired' WHERE card=? AND status!='retired'",
               (card,))
    if review_source is None:
        db.execute("INSERT INTO worker_route VALUES(?,?,?,'active')", (card, worker, source))
    if source == card and review_source is None:
        # The first retry after upgrade can predate worker_route.
        db.execute("DELETE FROM notice_target WHERE card=? AND worker<>?", (card, worker))
    else:
        db.execute("DELETE FROM notice_target WHERE card=?", (card,))
    db.execute("DELETE FROM review_target WHERE card=?", (card,))
    if review_source is not None:
        # Keep the current assignment even when no receipt survives. No
        # owner or warning is attached until a real attempt is reserved.
        db.execute("INSERT INTO review_target VALUES(?,?,?,NULL,?,0)",
                   (card, review_source, worker, revision))


def fence_busy_route(db, key, review_source, owner, revision, continued):
    """Invalidate unsent drafts even when another launch holds the card.

    Do not assign the next worker, reserve a message, or interrupt that
    launch. Every checked intent supersedes previous snapshots, including
    when there is no review, reservation, or optional return address.
    """
    worker, card, source = key
    current = db.execute("""SELECT source, worker, owner, revision
        FROM review_target WHERE card=? AND owner IS NOT NULL""", (card,)).fetchone()
    if current:
        same = current[:2] == (review_source, worker)
        unchanged = same and current[3] == revision and owner in (None, current[2])
        if same and continued and current[2] == owner and not unchanged:
            note_assignment(db, card, worker, review_source, revision, owner,
                            observe=False, source=source, continued_review=True)
            return  # The edit also advanced the assignment epoch.
        if not unchanged:
            db.execute("UPDATE review_target SET owner=NULL, uncertain=0 WHERE card=?", (card,))
    else:
        existing = db.execute("SELECT worker, owner, revision FROM notice_target WHERE card=?",
                              (card,)).fetchone()
        if existing and (source != card or worker != existing[0] or
                         (owner is not None and existing[1:] != (owner, revision))):
            db.execute("DELETE FROM notice_target WHERE card=?", (card,))
    advance_epoch(db, card)


def bound_link(db, key):
    """A confirmed assignment outranks an ambiguous legacy receipt."""
    worker, card, source = key
    for table in ("worker_route", "review_target", "retired_review"):
        if db.execute(f"SELECT 1 FROM {table} WHERE card=? AND worker=? AND source=?",
                      (card, worker, source)).fetchone():
            return True
    return False


def receipt_for(db, key):
    # Older clients used 'success' for exit zero even without turn.started.
    # Keep the original clock and addresses, never upgrade this to admission.
    return db.execute("""SELECT h.sent, h.taken, h.held,
        CASE d.result WHEN 'success' THEN 'uncertain' ELSE d.result END, d.epoch, d.discussion
        FROM handover h
        LEFT JOIN delivery_outcome d ON d.recipient=h.recipient AND d.card=h.card
            AND d.source=h.source AND d.first_attempt=h.sent
        WHERE h.recipient=? AND h.card=? AND h.source=?""", key).fetchone()


def separate_material(db, key):
    """Keep the previous timestamp out of the old client's exact-key lookup.

    Like a pending notice this is an internal key, never a new Craft link.
    An older client must still be able to deliver if the first request was
    locally busy. Keep only the last superseded material per link.
    """
    for table in ("handover", "delivery_outcome"):
        db.execute(f"""UPDATE OR REPLACE {table} SET source=?
            WHERE recipient=? AND card=? AND source=?""", ("material:" + key[2], *key))


def apply(db, op, key, now, *, elapsed=False, outcome=False, repeat=False, assign=False,
          owner=None, pending_for=None, revision=None, review_source=None,
          claim=None, protect=None, draft_epoch=None, snapshot=None, material=False,
          discussion=False):
    """A draft snapshots its epoch. Only send can reserve a new attempt."""
    if op not in {"send", "status", "write", "observe"}:
        raise ValueError("unknown action")
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS handover(
            recipient TEXT, card TEXT, source TEXT, sent INTEGER, taken INTEGER,
            held INTEGER NOT NULL, PRIMARY KEY(recipient,card,source)) WITHOUT ROWID""")
        # A reservation is not a successful send. Keep the original ledger
        # readable on rollback and store only the latest result, never the body.
        db.execute("""CREATE TABLE IF NOT EXISTS delivery_outcome(
            recipient TEXT, card TEXT, source TEXT, first_attempt INTEGER, result TEXT, epoch INTEGER,
            discussion INTEGER NOT NULL,
            PRIMARY KEY(recipient,card,source)) WITHOUT ROWID""")
        # Keep at most one optional return address for a card. No extra Craft
        # fields or changes to the old journal format are needed for rollback.
        db.execute("""CREATE TABLE IF NOT EXISTS notice_target(
            card TEXT PRIMARY KEY, worker TEXT, owner TEXT, revision TEXT) WITHOUT ROWID""")
        # A new review supersedes the previous return address, even when
        # the earlier client is still running. Never backfill old attempts.
        db.execute("""CREATE TABLE IF NOT EXISTS review_target(
            card TEXT PRIMARY KEY, source TEXT, worker TEXT, owner TEXT,
            revision TEXT, uncertain INTEGER NOT NULL) WITHOUT ROWID""")
        # A verified A -> B -> A transfer reuses a receipt key. Observation
        # alone never changes its clock or authorizes an alert. Keep one
        # short-lived intent, tied to the confirmed assignment and its epoch.
        db.execute("""CREATE TABLE IF NOT EXISTS review_return(
            card TEXT PRIMARY KEY, epoch INTEGER NOT NULL, owner TEXT NOT NULL) WITHOUT ROWID""")
        db.execute("""CREATE TABLE IF NOT EXISTS retired_review(
            card TEXT, source TEXT, worker TEXT, revision TEXT,
            PRIMARY KEY(card,source,worker,revision)) WITHOUT ROWID""")
        # A failed launch can remove a target. Keep the epoch even then so a
        # draft cannot become valid again merely because both targets are gone.
        db.execute("""CREATE TABLE IF NOT EXISTS assignment_epoch(
            card TEXT PRIMARY KEY, epoch INTEGER NOT NULL) WITHOUT ROWID""")
        db.execute("""CREATE TABLE IF NOT EXISTS worker_route(
            card TEXT, worker TEXT, source TEXT, status TEXT,
            PRIMARY KEY(card,worker,source)) WITHOUT ROWID""")
        target, card, source = key
        if pending_for is not None:
            # The caller re-reads the card. Compare its current stamp, recipient
            # and owner again at send time, in the same transaction as delivery.
            if review_source is None:
                attempt = db.execute("""SELECT h.sent FROM notice_target n JOIN handover h
                    ON h.recipient=n.worker AND h.card=n.card AND h.source=n.card
                    WHERE n.card=? AND n.worker=? AND n.owner=? AND n.revision=?""",
                    (card, pending_for, target, revision)).fetchone()
            else:
                attempt = db.execute("""SELECT h.sent FROM review_target n JOIN handover h
                    ON h.recipient=n.worker AND h.card=n.card AND h.source=n.source
                    WHERE n.card=? AND n.worker=? AND n.owner=? AND n.revision=?
                    AND n.source=? AND n.uncertain=1""",
                    (card, pending_for, target, revision, review_source)).fetchone()
            if (not attempt or type(attempt[0]) is not int or attempt[0] <= 0
                    or now - attempt[0] < NOTICE_DELAY):
                return "unavailable"
        prior = receipt_for(db, key)
        linked = card != source and pending_for is None and bound_link(db, key)
        # A separate conversation must not finish, restart or remove a
        # request, even if the latter predates outcomes or is locally busy.
        # Keep the original UUID on the wire and for assignment snapshots.
        separate = material and linked and not elapsed and (not outcome or discussion)
        receipt_key = key
        if separate:
            if prior and (prior[2] or (prior[3] == "denied" and not repeat)) and not outcome:
                return "unavailable"
            receipt_key = target, card, "material:" + source
            prior = receipt_for(db, receipt_key)
        if outcome:
            return (prior[3] or "unknown") if prior else "ready"
        if elapsed and prior:
            since = prior[0]
            return (f"recorded {now - since}" if type(since) is int and 0 < since <= now
                    else "recorded")
        # Old clients only reserved a slot. When the destination and work
        # still match, that slot can be reused after a failure or a crash.
        if prior and (prior[2] or (prior[3] == "denied" and not repeat)):
            return "unavailable"
        confirming = review_source is not None and pending_for is None
        # No mutation until the edited task, snapshot and routing lock agree.
        promote = ((assign or confirming) and not linked and card != source and
                   prior and prior[1] is None and prior[5] in (None, 1))
        if linked and not (material or assign or confirming):
            return "unavailable"
        if promote:
            prior = None
        recorded = prior and not repeat and (
            prior[1] is not None or prior[3] == "accepted")
        retired = confirming and db.execute("""SELECT 1 FROM retired_review
                WHERE card=? AND source=? AND worker=? AND revision=?""",
                (card, source, target, revision)).fetchone()
        # A return assignment and an initial assignment share the same
        # status -> final Craft re-read -> send/write protocol. A stale
        # ticket cannot be reused after a change of worker or reviewer.
        # After a hand-off even a delayed, unlabelled material link must
        # be checked again. Do not promote discussion to an assignment.
        recheck = (material and not recorded and (separate or
                   (prior is not None and (prior[4] or 0) != assignment_epoch(db, card))))
        if assign or recheck:
            epoch = assignment_epoch(db, card)
            ticket = route_snapshot(epoch, key, revision, owner, False, repeat,
                                    mode="assign" if assign else "material")
            if op != "status" and ticket != snapshot:
                return "unavailable"
        elif snapshot is not None and not confirming:
            return "unavailable"
        if not confirming and pending_for is None and not recorded:
            route = db.execute("""SELECT status FROM worker_route
                WHERE card=? AND worker=? AND source=?""", (card, target, source)).fetchone()
            if route and (route[0] == "retired" or
                          (not assign and (route[0] == "check" or
                                           (source != card and not separate)))):
                return "unavailable"
            if prior and not route and (card == source or assign):
                # A legacy reservation cannot supersede a later assignment.
                if db.execute("""SELECT 1 FROM worker_route
                        WHERE card=? AND status!='retired'""", (card,)).fetchone():
                    return "unavailable"
        if confirming and prior and not recorded:
            # A different assignment still requires observation first.
            # Never upgrade a stale ticket into a fresh send on its own.
            current = db.execute("""SELECT source, worker, revision, owner
                FROM review_target WHERE card=?""", (card,)).fetchone()
            # A new edit stamp on the same review needs a fresh Craft read,
            # not a fictional return to a different employee.
            recorded = bool(retired) or current is not None and (
                current[:2] != (source, target)
                or (current[2] != revision and not repeat)
                or (current[2] == revision and owner is not None and
                    current[3] is not None and current[3] != owner))
        # An edited review needs a snapshot even when the worker's chat is
        # already busy. Only the checked send can fence the old owner.
        if (prior and not recorded and op == "status" and claim and
                not (confirming and repeat) and not claim()):
            return "busy"
        if confirming:
            # Compare in the same transaction as the reservation or change.
            # A locally re-read epoch at write time misses concurrent changes
            # between the sender's status and the first line of write.
            epoch = assignment_epoch(db, card)
            seen = route_snapshot(epoch, key, revision, owner, True, repeat)
            free = route_snapshot(epoch, key, revision, owner, False, repeat)
            if op == "status":
                return "recorded " + seen if recorded else "ready " + free
            if snapshot == seen:
                if op == "write":
                    return True, epoch
                op = "observe"  # Even when the receipt has since vanished.
            elif snapshot != free or op == "observe":
                return "unavailable"
            elif recorded:
                return "recorded"  # Other clients may share the journal.
        if op == "write":
            return bool(recorded), assignment_epoch(db, card)
        if retired:
            return "recorded" if recorded else "unavailable"
        # A confirmed reassignment supersedes old work even when the
        # original reservation vanished after status or during the guard.
        # Never allow a stale draft to restore its own earlier assignment.
        fresh = draft_epoch is None or assignment_epoch(db, card) == draft_epoch
        assigning = assign or card == source or confirming
        continuing = bool(confirming and prior and repeat)
        # Only a fresh ticket for the exact return can use its new owner.
        # A normal retry, an edit or an old unbound attempt cannot bind one.
        returned = bool(confirming and prior and owner is not None and db.execute(
            """SELECT 1 FROM review_return r JOIN review_target n USING(card)
               WHERE r.card=? AND r.epoch=? AND r.owner=? AND n.owner IS NULL
                 AND n.source=? AND n.worker=? AND n.revision=?""",
            (card, epoch, owner, source, target, revision)).fetchone())
        if op in {"send", "observe"} and (not recorded or confirming):
            if protect and not protect(exclusive=assigning or (material and bool(prior))):
                if fresh and (assign or confirming):
                    fence_busy_route(db, key, review_source, owner, revision, continuing)
                    if returned:
                        remember_return(db, card, owner)
                return "busy"
        if confirming and fresh and (recorded or op == "observe"):
            returning = owner is not None and prior and prior[1] is None and prior[5] == 0 and db.execute(
                """SELECT 1 FROM review_target n WHERE n.card=? AND n.worker<>? AND n.revision<>?
                   AND EXISTS(SELECT 1 FROM retired_review r WHERE r.card=n.card
                              AND r.worker=? AND r.source=?)""",
                (card, target, revision, target, source)).fetchone()
            note_assignment(db, card, target, review_source, revision, owner, observe=True)
            if returning:
                remember_return(db, card, owner)
        if recorded:
            return "recorded"
        if op == "status":
            return "ready " + ticket if assign or recheck else "ready"
        if op == "observe":
            return "unavailable"
        if (assigning or material) and not fresh:
            return "unavailable"
        # Invalidate obsolete drafts and return addresses even if the new
        # chat is busy. This does not reserve a send or arm a new notice.
        if assigning and prior and not confirming:
            assigned = db.execute("""SELECT worker, owner, revision
                FROM notice_target WHERE card=?""", (card,)).fetchone()
            if assigned and assigned[0] != target:
                return "unavailable"
            if db.execute("SELECT 1 FROM review_target WHERE card=?", (card,)).fetchone():
                return "unavailable"
            if assigned and owner is not None and assigned[1:] != (owner, revision):
                if not assign and assigned[1] != owner:
                    return "unavailable"
                # A fresh check of the same work survives unrelated edits.
                # The old attempt can never authorize a new warning.
                db.execute("DELETE FROM notice_target WHERE card=?", (card,))
        if assigning:
            note_assignment(db, card, target, review_source, revision, owner, observe=False,
                            source=source, continued_review=continuing)
        elif material and not prior and not separate:
            # Legacy clients delivered a return as a normal material link.
            # It can invalidate the old read, never choose the new assignee.
            db.execute("""UPDATE worker_route SET status='check'
                WHERE card=? AND worker<>? AND status!='retired'""", (card, target))
            advance_epoch(db, card)
        if promote:
            separate_material(db, key)
        # Persist a confirmed routing change before testing chat occupancy.
        # A busy chat must not create an attempt or restore a stale owner.
        if claim is not None and not claim():
            if returned:
                remember_return(db, card, owner)
            return "busy"
        # A return is a new reservation even when it reuses an older row.
        # Only a real retry may keep a prior clock after a Cloud refusal.
        retry = prior is not None and not returned
        first_attempt = prior[0] if retry else now
        if returned:
            # The older client also uses this timestamp for its delay gate.
            db.execute("UPDATE handover SET sent=? WHERE recipient=? AND card=? AND source=?",
                       (now, *receipt_key))
        elif not prior:
            db.execute("INSERT INTO handover VALUES(?,?,?,?,NULL,0)", (*receipt_key, now))
        # A new discussion can reuse a link from before this journal was
        # introduced. Never downgrade a known assignment into a discussion.
        is_discussion = material and (not prior or prior[5] in (None, 1))
        db.execute("INSERT OR REPLACE INTO delivery_outcome VALUES(?,?,?,?,?,?,?)",
                   (*receipt_key, first_attempt, "unknown", assignment_epoch(db, card),
                    int(is_discussion)))
        if assigning and (not prior or returned) and owner is not None:
            if review_source is not None:
                db.execute("UPDATE review_target SET owner=? WHERE card=?", (owner, card))
            else:
                db.execute("INSERT OR REPLACE INTO notice_target VALUES(?,?,?,?)",
                           (card, target, owner, revision))
        return "deliver", first_attempt, retry, receipt_key


def finish(db, key, first_attempt, result):
    """The per-chat lock still belongs to this invocation."""
    db.execute("""UPDATE delivery_outcome SET result=?
        WHERE recipient=? AND card=? AND source=? AND first_attempt=?""",
               (result, *key, first_attempt))


def launch(guard, execute, target, body):
    """Serialize admission, not turn completion or bookkeeping."""
    try:
        return execute(target, body)
    finally:
        guard.close()


def action(config, state, op, key, now, *, interactive, execute, read_note=None,
           elapsed=False, outcome=False, repeat=False, assign=False, pending_for=None, owner=None,
           revision=None, question=False,
           review=False, no_notice=False, recorded_only=False, snapshot=None,
           can_launch=None, sender=None, discussion=False, consult=False, clarify=False):
    target, card, source = key
    if op not in {"status", "send", "write"}:
        raise ValueError("unknown action")
    identifier(target)
    craft_id(card)
    craft_id(source)
    validate(config)
    if consult or clarify:
        # --sender is only a claim. The recipient still checks the signed
        # source and its author in Craft. Neither mode can carry a work order.
        limited = config.get("consult", {})
        manager = limited.get(target)
        if (consult == clarify or op == "write" or question or discussion or assign or review
                or recorded_only or no_notice or card.lower() == source.lower()
                or card in {config.get("inbox"), config.get("staff")}
                or identifier(sender) == target
                or any(x is not None for x in (owner, revision, pending_for, snapshot))):
            raise ValueError("expected one question between distinct colleagues")
        if consult:
            if sender != manager:
                raise ValueError("expected the current manager of a limited contact")
        else:
            # A participant on limited intake can also ask the other party.
            # Two direct contacts keep their existing route and receipt.
            pair = {target, sender}
            if not pair.issubset(all_contacts(config)) or pair.isdisjoint(limited):
                raise ValueError("expected a limited contact and a registered colleague")
        # Never reuse a receipt for a job, a different purpose, or a manager
        # whose responsibilities were transferred to someone else.
        prefix = "consult:" + manager if consult else "clarify:" + sender
        key = target, card, prefix + ":" + source
    elif target not in config["channels"]:
        raise ValueError("unregistered destination")
    elif sender is not None and (op == "send" or not (assign or review) or pending_for
                                 or identifier(sender) not in config["channels"] or sender == target):
        raise ValueError("expected two different existing colleagues")

    if elapsed and (op != "status" or review):
        raise ValueError("elapsed time is only for ordinary status")
    if outcome and (op != "status" or elapsed or (review and pending_for is None)):
        raise ValueError("outcome requires a single status lookup")
    if repeat and (elapsed or outcome or recorded_only):
        raise ValueError("a repeat requires an actionable route")
    if assign and (review or question or pending_for is not None or outcome or elapsed or
                   card in {config.get("inbox"), config.get("staff")}):
        raise ValueError("expected a work assignment")
    material = (not (review or assign or question or consult or clarify) and pending_for is None and
                card != source and card not in {config.get("inbox"), config.get("staff")})
    if discussion and not (material and outcome):
        raise ValueError("discussion selects the outcome of an ordinary material link")
    if snapshot is not None and (not (review or assign or material) or op == "status" or
                                 pending_for is not None):
        raise ValueError("unexpected assignment snapshot")
    if revision is not None:
        revision_id(revision)
    if recorded_only:
        if op != "write" or not review or pending_for is not None:
            raise ValueError("expected review observation")
        # An owner, when present, must match the status snapshot. It never
        # grants permission to warn about an unbound historical attempt.
        if owner is None:
            no_notice = True
    if no_notice and (not review or owner is not None or pending_for is not None):
        raise ValueError("no-notice requires a review without a return address")
    if review:
        if (question or card.lower() == source.lower() or revision is None or
                card in {config.get("inbox"), config.get("staff")}):
            raise ValueError("expected a specific review and a card revision")
    elif card != source and (owner is not None or pending_for is not None or revision is not None):
        raise ValueError("a return address requires an assignment or an explicit review")
    if pending_for is not None:
        if (op not in {"status", "send"} or owner is not None or
                pending_for == target or identifier(pending_for) not in config["channels"]):
            raise ValueError("expected a distinct registered owner")
    elif not no_notice and (owner is not None or revision is not None):
        if revision is None or owner == target or identifier(owner) not in config["channels"]:
            raise ValueError("expected both a verified owner and a card revision")
    # Compare reserved destinations defensively, but only allow their exact
    # configured spellings for the two exceptional routing cases.
    if {card.lower(), source.lower()} & {config[k].lower() for k in
                                        ("board", "guide", "contacts", "workguide") if k in config}:
        raise ValueError("expected a work item or a result")
    for queue, desk in (("inbox", "intake"), ("staff", "hr")):
        if queue not in config:
            continue
        address = config[queue]
        if source.lower() == address.lower() or (card.lower() == address.lower() and
                                                 (card != address or target != config[desk])):
            raise ValueError("expected a distinct request for the responsible desk")
    if op in {"write", "send"} and not interactive:
        raise ValueError("interactive delivery required")
    if op == "write" and (card in {config.get("inbox"), config.get("staff")}
                          or (read_note is None and not recorded_only)):
        raise ValueError("only colleagues can write about a board item")
    if question and (op not in {"status", "send"} or card.lower() == source.lower() or
                     card in {config.get("inbox"), config.get("staff")} or
                     pending_for is not None or owner is not None or revision is not None):
        raise ValueError("expected a follow-up in an existing conversation")
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    if state.is_symlink() or state.stat().st_uid != os.getuid() or state.stat().st_mode & 0o077:
        raise PermissionError("unsafe state directory")
    if (state / "paused").exists() and op != "status":
        return "paused"
    with ExitStack() as sending, ExitStack() as routing:
        with closing(sqlite3.connect(state / "handover.sqlite", timeout=8)) as db:
            body = None
            # An owner seeing a delay has not taken the work. Keep the notice
            # distinct from the task and never send the worker another message.
            if pending_for is not None and review:
                key = (target, card, "pending-review:" + source)
                base = "craftdocs://open?spaceId=" + config["space"] + "&blockId="
                body = (f'По [этой версии]({base}{source}) ещё нет заключения. '
                        f'Посмотри, нужна ли помощь с [проверкой]({base}{card}).')
            elif pending_for is not None:
                key = (target, card, "pending:" + pending_for)
                body = (f'У [задачи](craftdocs://open?spaceId={config["space"]}&blockId={card}) '
                        'есть исполнитель, но пока не видно начала работы. Посмотри, что мешает.')
            draft_epoch = None
            if op == "write":
                initial = apply(db, "write", key, 0, review_source=source if review else None,
                                revision=revision, owner=owner, snapshot=snapshot, repeat=repeat,
                                assign=assign, material=material)
                if isinstance(initial, str):
                    return initial
                recorded, draft_epoch = initial
                if recorded_only or recorded:
                    if not review:
                        return "recorded"
                    # Recheck after the release guard. If the receipt vanished
                    # during that check, this path still cannot submit.
                    op = "observe"
                else:
                    # No transaction is open while the sender is writing.
                    body = message(config, target, card, source, read_note())
                    if (state / "paused").exists():
                        return "paused"
                    op = "send"
            # Check after composing but before a stale draft can overwrite
            # the new assignee's pending reminder or reserve an attempt.
            if op in {"send", "observe"}:
                if can_launch is not None and not can_launch():
                    return "unavailable"
                # A pause may have started while we waited for the shared
                # release lock. Recheck under it before reserving an attempt
                # or changing a review's owner, even on an unchanged install.
                if (state / "paused").exists():
                    return "paused"
            # Capture the time after composing the note, just before launch.
            now = now() if callable(now) else now
            result = apply(db, op, key, now, elapsed=elapsed, outcome=outcome, repeat=repeat,
                           owner=owner, pending_for=pending_for, revision=revision,
                           review_source=source if review else None, draft_epoch=draft_epoch,
                           snapshot=snapshot, assign=assign, material=material, discussion=discussion,
                           protect=lambda exclusive: claim_route(
                               routing, state, card, exclusive=exclusive),
                           claim=lambda: claim_chat(sending, state, target))
        if isinstance(result, str):
            # A local lock only tells us another sender holds the route or
            # destination. The receiving chat may even be idle.
            return result
        outcome, first_attempt, retry, key = result
        with closing(sqlite3.connect(state / "handover.sqlite", timeout=8)) as db, db:
            # The reservation is durable before invoking the interactive client.
            try:
                receipt = launch(routing, execute, target, body or message(
                    config, target, card, source, question=question, consult=consult, clarify=clarify))
                if receipt != "accepted":
                    raise SubmissionUncertain()
            except SubmissionUncertain as exc:
                # A slow or successful review is not an outage. Only a known
                # ambiguous exit can enable the owner's one-time check.
                finish(db, key, first_attempt, "started" if isinstance(exc, StartedWithoutResult)
                       else "uncertain")
                if review and owner is not None:
                    # A concurrent edit can advance the revision while this
                    # launch is pending. Only a verified continuation keeps
                    # this non-null owner on the same material and reviewer.
                    db.execute("""UPDATE review_target SET uncertain=1 WHERE card=?
                        AND source=? AND worker=? AND owner=?""",
                        (card, source, target, owner))
                db.commit()
                raise
            except PermissionError:
                finish(db, key, first_attempt, "denied")
                db.commit()
                raise
            except (FileNotFoundError, NotSubmitted) as exc:
                if retry:
                    finish(db, key, first_attempt, "not_sent")
                else:
                    removed = db.execute("""DELETE FROM handover WHERE recipient=? AND card=?
                               AND source=? AND sent=? AND taken IS NULL AND held=0""",
                               (*key, now))
                    db.execute("""DELETE FROM delivery_outcome
                        WHERE recipient=? AND card=? AND source=?""", key)
                    if removed.rowcount and review and pending_for is None:
                        # Release only this attempt, never the assignment.
                        db.execute("""UPDATE review_target SET owner=NULL, uncertain=0
                            WHERE card=? AND source=? AND worker=? AND owner IS ?""",
                            (card, source, target, owner))
                    elif removed.rowcount and owner is not None:
                        db.execute("DELETE FROM notice_target WHERE card=? AND worker=?",
                                   (card, target))
                if isinstance(exc, NotSubmitted):
                    # Only Cloud can confirm an active turn. Stable ordering
                    # breaks ties if both parties are waiting for each other.
                    if str(exc) == "busy" and sender and sender > target:
                        return "busy yield"
                    return str(exc)
                db.commit()
                raise
            else:
                finish(db, key, first_attempt, "accepted")
                if review and pending_for is None:
                    db.execute("""UPDATE review_target SET uncertain=0 WHERE card=?
                        AND source=? AND worker=? AND (revision=? OR owner=?)""",
                        (card, source, target, revision, owner))
        return outcome


def private_line(prompt):
    # Do not silently fall back to an echoing terminal on setup failure.
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass(prompt)


class RouteParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "invalid choice or route\n")


def main():
    os.umask(0o077)
    parser = RouteParser(allow_abbrev=False)
    parser.add_argument("action", choices=("status", "send", "write", "check"))
    parser.add_argument("key", nargs="*")
    parser.add_argument("--elapsed", action="store_true")
    parser.add_argument("--outcome", action="store_true")
    parser.add_argument("--discussion", action="store_true")
    parser.add_argument("--repeat", action="store_true")
    parser.add_argument("--question", action="store_true")
    parser.add_argument("--consult", action="store_true")
    parser.add_argument("--clarify", action="store_true")
    parser.add_argument("--review", action="store_true")
    parser.add_argument("--assign", action="store_true")
    parser.add_argument("--sender", metavar="THREAD")
    parser.add_argument("--no-notice", action="store_true")
    parser.add_argument("--recorded-only", action="store_true")
    parser.add_argument("--snapshot", metavar="SNAPSHOT")
    parser.add_argument("--pending-for", metavar="THREAD")
    parser.add_argument("--owner", metavar="THREAD")
    parser.add_argument("--revision", metavar="STAMP")
    if len(sys.argv) != 2:
        parser.error("provide only the action on the command line")
    op = sys.argv[1]
    with ExitStack() as launching:
        activation = pin_activation(launching) if op in {"send", "write"} else None
        run_cli(parser, op, launching, activation)


def run_cli(parser, op, launching, activation):
    # Pin the package before reading either prompt. A retired process must
    # not follow the new symlink and mistake the rollout for its own release.
    package = Path(sys.argv[0]).resolve(strict=True)
    interactive = os.isatty(0) and os.isatty(1) and os.access(CODEX, os.X_OK)
    route = ""
    if op in {"status", "send", "write"}:
        if interactive:
            route = private_line("Адреса и параметры: ")
        elif op == "status" and not os.isatty(0):
            route = sys.stdin.readline(512)
        else:
            raise ValueError("interactive delivery required")
    if len(route) >= 512:
        raise ValueError("route too long")
    args = parser.parse_args([op, *route.split()])
    with zipfile.ZipFile(package) as bundle:
        config = validate(json.loads(bundle.read("directory.json")))
    if args.action == "check":
        if (args.key or args.elapsed or args.outcome or args.repeat or args.question or
                args.consult or args.clarify or
                args.review or args.assign or args.no_notice or args.discussion or
                args.recorded_only or args.snapshot is not None or
                any(x is not None for x in (args.pending_for, args.owner, args.revision, args.sender))
                or not os.access(CODEX, os.X_OK)):
            raise ValueError("client missing")
        print("ready", len(config["channels"]))
        return
    state = Path.home() / ".local/state/company-handover"
    if len(args.key) != 3:
        raise ValueError("expected three references")
    # Hold the shared lock only from the final check through passing the
    # message to the client. Neither composing nor waiting for a reply blocks a release.
    print(action(config, state, args.action, tuple(args.key), lambda: int(time.time()),
                 elapsed=args.elapsed, outcome=args.outcome, repeat=args.repeat,
                 discussion=args.discussion, consult=args.consult, clarify=args.clarify,
                 question=args.question, review=args.review, assign=args.assign, sender=args.sender,
                 pending_for=args.pending_for, no_notice=args.no_notice,
                 recorded_only=args.recorded_only, snapshot=args.snapshot,
                 owner=args.owner, revision=args.revision, interactive=interactive,
                 can_launch=lambda: current_release(launching, package, activation),
                 execute=lambda target, body: dispatch(target, body, started=launching.close),
                 read_note=lambda: private_line("Сообщение коллеге без ссылок: ")))


if __name__ == "__main__":
    try:
        main()
    except StartedWithoutResult:
        sys.exit("Рабочий чат начал обрабатывать сообщение. Результат неизвестен. "
                 "Сверь карточку. Если дело не сдвинулось, повтори сообщение до успеха.")
    except SubmissionUncertain as exc:
        hint = {
            "quiet": "Клиент не сообщил об открытии чата. ",
            "active": "Возможно, чат занят. ",
            "opened": "Чат открыт, начало хода неизвестно. ",
        }.get(exc.phase, "")
        sys.exit("Неясно, дошло ли сообщение. " + hint + "Проверь свои назначения в «К действию». "
                 "Если коллега ждёт твоего шага, сделай его. "
                 "Сверь карточку и повтори сообщение до успеха с паузами, пока просьба актуальна. "
                 "При задержке попроси помощи у руководителя.")
    except (EOFError, PermissionError, ValueError, TypeError, KeyError, sqlite3.Error, OSError,
            zipfile.BadZipFile, getpass.GetPassWarning):
        sys.exit("Не удалось проверить связь. Сверь карточку и доступ. При временном сбое "
                 "повтори отправку. Отказ в доступе передай ответственному.")
