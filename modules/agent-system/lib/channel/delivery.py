"""One synchronous action in the existing company workspace. No timer or server."""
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
    """The client exited after a possible submission. Do not resend."""


def current_release(resources, package):
    """Serialize the actual launch with the switch of the installed client."""
    home = Path.home() / ".local"
    root = home / "share/company-handover"
    active = home / "bin/company-handover"
    try:
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        resources.callback(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_SH)
        return (package.parent == root and active.is_symlink()
                and active.resolve(strict=True) == package)
    except (OSError, RuntimeError):
        return False


def submit(target, body, *, started=None):
    """Resume one admitted thread. No transcript, prompt file or shell."""
    # The operator's home on the relay is not a checkout. The only workspace
    # is the existing Cloud thread. Never start a local task or grant trust.
    args = [CODEX, "exec", "--skip-git-repo-check", "resume", "--cloud",
            "--json", identifier(target), "-"]
    data = body.encode("utf-8")
    if not 0 < len(data) <= 4096:
        raise ValueError("invalid message size")
    # In CLI 0.180.0 these exact errors precede thread.started and turn/start.
    # Any other output, including a prior event or warning, is ambiguous.
    refusals = {
        b"Error: remote thread already has an active turn\n": "busy",
        b"Error: Not inside a trusted directory and --skip-git-repo-check was not specified.\n":
            "unavailable",
    }
    with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT) as proc:
        with proc.stdin:
            proc.stdin.write(data)
        if started is not None:
            started()
        prefix = proc.stdout.read(max(map(len, refusals)) + 1)
        while proc.stdout.read(65536):
            pass
        code = proc.wait()
    if code == 1 and prefix in refusals:
        raise NotSubmitted(refusals[prefix])
    if code:
        raise SubmissionUncertain()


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
                      "inbox", "intake", "channels", "staff", "hr"}:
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
    if "inbox" in config or "intake" in config:
        if "inbox" not in config or identifier(config.get("intake")) not in channels:
            raise ValueError("unregistered intake desk")
    if "hr" in config or "staff" in config:
        if "staff" not in config or identifier(config.get("hr")) not in channels or not config.get("workguide"):
            raise ValueError("HR or employee guide unavailable")
    return config


def message(config, target, card, source, note=None, *, question=False):
    # Board and task can live in different Craft documents. Address the block
    # in its space, without assuming it belongs to the board's document.
    base = "craftdocs://open?spaceId=" + config["space"] + "&blockId="
    link = lambda label, ref: "[" + label + "](" + base + craft_id(ref) + ")"
    # Answering a question does not, by itself, put work in anyone's queue.
    commitment = "Если поручаешь работу коллеге, сначала поставь её в его очередь и напиши ему. "
    if question:
        # A follow-up in an owned conversation is not a new assignment.
        return (f'В {link("обращении", card)} остался {link("вопрос", source)}. '
                f'{commitment}В той же карточке свяжи ответ с вопросом.')
    # A hand-off should be possible without the recipient's earlier chat.
    # One link gives both the workflow and the employee directory.
    contact = (link("Как передать дело", config["workguide"]) if "workguide" in config
               else link("Контакты", config["contacts"]))
    if card == config.get("staff"):
        if note is not None or target != config["hr"]:
            raise ValueError("only personnel intake may use this channel")
        return (f'В {link("«Сотрудниках»", card)} новая {link("карточка", source)}. '
                'Проверь основание для найма и запас по лимитам. '
                f'{link("Приём на работу", config["workguide"])}')
    if card == config.get("inbox"):
        if note is not None:
            raise ValueError("the original request stays in the inbox")
        return (f'Во {link("«Входящих»", card)} открой {link("обращение", source)}. '
                'Укажи в его карточке ответственного. '
                f'{commitment}Итог оставь в обращении. Если нужна работа, дай ссылку на задачу или проект. '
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
        'Если ты исполнитель и дело ещё не начато, отметь начало. '
        'Если нужно решение владельца, сразу передай ему новый вывод '
        'со ссылкой и поясни, что это меняет.')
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
    name = "posting-" + hashlib.sha256(target.encode("ascii")).hexdigest()
    # The file has no contents. A kernel lock disappears on exit, including a
    # crash. Never unlink a live lock file: another process could open a new inode.
    flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(state / name, flags, 0o600)
    resources.callback(os.close, fd)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def apply(db, op, key, now, *, elapsed=False, owner=None, pending_for=None,
          revision=None, review_source=None, claim=None):
    """Check one handover and record only an actual submission attempt."""
    if op not in {"send", "status"}:
        raise ValueError("unknown action")
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS handover(
            recipient TEXT, card TEXT, source TEXT, sent INTEGER, taken INTEGER,
            held INTEGER NOT NULL, PRIMARY KEY(recipient,card,source)) WITHOUT ROWID""")
        # Keep at most one optional return address for a card. No extra Craft
        # fields or changes to the old journal format are needed for rollback.
        db.execute("""CREATE TABLE IF NOT EXISTS notice_target(
            card TEXT PRIMARY KEY, worker TEXT, owner TEXT, revision TEXT) WITHOUT ROWID""")
        # A new review supersedes the previous return address, even when
        # the earlier client is still running. Never backfill old attempts.
        db.execute("""CREATE TABLE IF NOT EXISTS review_target(
            card TEXT PRIMARY KEY, source TEXT, worker TEXT, owner TEXT,
            revision TEXT, uncertain INTEGER NOT NULL) WITHOUT ROWID""")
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
        row = db.execute("""SELECT sent FROM handover
            WHERE recipient=? AND card=? AND source=?""", key).fetchone()
        if row:
            if elapsed and type(row[0]) is int and 0 < row[0] <= now:
                return f"recorded {now - row[0]}"
            return "recorded"
        if op == "status":
            return "ready"
        # Test after existing receipts and before either table changes. A
        # busy chat has not been called, so the next board read can try again.
        if claim is not None and not claim():
            return "busy"
        db.execute("INSERT INTO handover VALUES(?,?,?,?,NULL,0)", (*key, now))
        if card == source or (review_source is not None and pending_for is None):
            db.execute("DELETE FROM notice_target WHERE card=?", (card,))
            db.execute("DELETE FROM review_target WHERE card=?", (card,))
            if review_source is not None:
                db.execute("INSERT INTO review_target VALUES(?,?,?,?,?,0)",
                           (card, source, target, owner, revision))
            elif owner is not None:
                db.execute("INSERT INTO notice_target VALUES(?,?,?,?)",
                           (card, target, owner, revision))
        return "deliver"


def action(config, state, op, key, now, *, interactive, execute, read_note=None,
           elapsed=False, pending_for=None, owner=None, revision=None, question=False,
           review=False, can_launch=None):
    target, card, source = key
    identifier(target)
    craft_id(card)
    craft_id(source)
    if target not in validate(config)["channels"]:
        raise ValueError("unregistered destination")
    if elapsed and op != "status":
        raise ValueError("elapsed time is available only for status")
    if revision is not None:
        revision_id(revision)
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
    elif owner is not None or revision is not None:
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
    if op == "write" and (card in {config.get("inbox"), config.get("staff")} or read_note is None):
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
    with ExitStack() as sending:
        with closing(sqlite3.connect(state / "handover.sqlite", timeout=8)) as db:
            body = None
            # An owner seeing a delay has not taken the work. Keep the notice
            # distinct from the task and never send the worker another message.
            if pending_for is not None and review:
                key = (target, card, "pending-review:" + source)
                base = "craftdocs://open?spaceId=" + config["space"] + "&blockId="
                body = (f'По [этой версии]({base}{source}) ещё нет заключения. '
                        f'Возможно, просьба не дошла. Посмотри, нужна ли помощь '
                        f'с [проверкой]({base}{card}).')
            elif pending_for is not None:
                key = (target, card, "pending:" + pending_for)
                body = (f'У [задачи](craftdocs://open?spaceId={config["space"]}&blockId={card}) '
                        'есть исполнитель, но пока не видно начала работы. Посмотри, что мешает.')
            if op == "write":
                if apply(db, "status", key, 0) == "recorded":
                    return "recorded"
                # No transaction is open while the sender is writing.
                body = message(config, target, card, source, read_note())
                if (state / "paused").exists():
                    return "paused"
                op = "send"
            # Check after composing but before a stale draft can overwrite
            # the new assignee's pending reminder or reserve an attempt.
            if op == "send" and can_launch is not None and not can_launch():
                return "unavailable"
            # Capture the time after composing the note, just before launch.
            now = now() if callable(now) else now
            outcome = apply(db, op, key, now, elapsed=elapsed, owner=owner,
                            pending_for=pending_for, revision=revision,
                            review_source=source if review else None,
                            claim=lambda: claim_chat(sending, state, target))
        if outcome == "deliver":
            # The reservation is durable before invoking the interactive client.
            try:
                execute(target, body or message(config, target, card, source, question=question))
            except SubmissionUncertain:
                # A slow or successful review is not an outage. Only a known
                # ambiguous exit can enable the owner's one-time check.
                if review and owner is not None:
                    with closing(sqlite3.connect(state / "handover.sqlite", timeout=8)) as db, db:
                        db.execute("""UPDATE review_target SET uncertain=1 WHERE card=?
                            AND source=? AND worker=? AND owner=? AND revision=?""",
                            (card, source, target, owner, revision))
                raise
            except (FileNotFoundError, NotSubmitted) as exc:
                # Only a known pre-submission failure releases this reservation.
                # Denials, disconnects and unknown outcomes stay recorded.
                with closing(sqlite3.connect(state / "handover.sqlite", timeout=8)) as db, db:
                    removed = db.execute("""DELETE FROM handover WHERE recipient=? AND card=?
                               AND source=? AND sent=? AND taken IS NULL AND held=0""",
                               (*key, now))
                    if removed.rowcount and owner is not None:
                        if review:
                            db.execute("""DELETE FROM review_target WHERE card=? AND source=?
                                AND worker=? AND owner=? AND revision=?""",
                                (card, source, target, owner, revision))
                        else:
                            db.execute("DELETE FROM notice_target WHERE card=? AND worker=?",
                                       (card, target))
                if isinstance(exc, NotSubmitted):
                    return str(exc)
                raise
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
    parser.add_argument("--question", action="store_true")
    parser.add_argument("--review", action="store_true")
    parser.add_argument("--pending-for", metavar="THREAD")
    parser.add_argument("--owner", metavar="THREAD")
    parser.add_argument("--revision", metavar="STAMP")
    if len(sys.argv) != 2:
        parser.error("provide only the action on the command line")
    op = sys.argv[1]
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
        if (args.key or args.elapsed or args.question or args.review or any(x is not None for x in
                                          (args.pending_for, args.owner, args.revision))
                or not os.access(CODEX, os.X_OK)):
            raise ValueError("client missing")
        print("ready", len(config["channels"]))
        return
    state = Path.home() / ".local/state/company-handover"
    if len(args.key) != 3:
        raise ValueError("expected three references")
    # Hold the shared lock only from the final check through passing the
    # message to the client. Neither composing nor waiting for a reply blocks a release.
    with ExitStack() as launching:
        print(action(config, state, args.action, tuple(args.key), lambda: int(time.time()),
                     elapsed=args.elapsed, question=args.question, review=args.review,
                     pending_for=args.pending_for,
                     owner=args.owner, revision=args.revision, interactive=interactive,
                     can_launch=lambda: current_release(launching, package),
                     execute=lambda target, body: submit(target, body, started=launching.close),
                     read_note=lambda: private_line("Сообщение коллеге без ссылок: ")))


if __name__ == "__main__":
    try:
        main()
    except SubmissionUncertain:
        sys.exit("Неясно, дошло ли сообщение. Не дублируй его. Сверь ход работы в карточке. "
                 "Если нужна помощь, сообщи руководителю, какое дело задержалось.")
    except (EOFError, PermissionError, ValueError, TypeError, KeyError, sqlite3.Error, OSError,
            zipfile.BadZipFile, getpass.GetPassWarning):
        sys.exit("Не удалось проверить связь. Остановись и сверь состояние дела в карточке. "
                 "Не повторяй отправку, пока причина не ясна.")
