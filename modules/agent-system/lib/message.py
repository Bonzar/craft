"""One message to an existing Cloud thread. Run in the sender's own terminal.

The caller verifies the employee, authorization and current request in Craft.
No remote helper, stored directory, transcript, delivery table or background job.
"""
import getpass
import json
import os
import re
import selectors
import subprocess
import sys
import warnings

ID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", re.I | re.ASCII)


def parse(raw):
    def unique(pairs):
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError("duplicate field")
        return fields
    return json.loads(raw, object_pairs_hook=unique)


def format_message(fields):
    if not isinstance(fields, dict):
        raise ValueError("invalid message")
    if "notice" in fields:
        if (set(fields) != {"thread", "space", "source", "author", "notice"} or
                any(not isinstance(fields[k], str) or not ID.fullmatch(fields[k])
                    for k in ("thread", "space", "source"))):
            raise ValueError("invalid notice")
        name, kind = fields["author"], fields["notice"]
        if (not isinstance(name, str) or not 1 <= len(name) <= 48 or not name[0].isalpha()
                or not all(c.isalnum() or c == "-" for c in name)
                or kind not in ("consult", "clarify")):
            raise ValueError("invalid notice")
        label = "Вопрос о готовности" if kind == "consult" else "Уточнение"
        link = "craftdocs://open?spaceId=" + fields["space"] + "&blockId=" + fields["source"]
        return f"{name} · [{label}]({link})"
    ids = set(fields) - {"text"}
    if ("text" not in fields or ids not in ({"thread"}, {"thread", "space", "card", "source"}) or
            any(not isinstance(fields[k], str) or not ID.fullmatch(fields[k]) for k in ids)):
        raise ValueError("invalid destination")
    text = fields["text"]
    if (not isinstance(text, str) or not 0 < len(text) <= 500 or
            not text.isprintable() or text != text.strip() or
            text.startswith(("/", "-", "@")) or re.search(r"://|www\.|[<>\[\]\\]", text, re.I)):
        raise ValueError("expected a plain request")
    if "card" not in fields:
        return text
    base = "craftdocs://open?spaceId=" + fields["space"] + "&blockId="
    text += "\n[Задача](" + base + fields["card"] + ")"
    if fields["source"] != fields["card"]:
        text += " · [Материал](" + base + fields["source"] + ")"
    return text


def error_events(prefix):
    """Extract diagnostics from typed, pre-start errors only."""
    for line in prefix.splitlines():
        try:
            event, _ = json.JSONDecoder().raw_decode(line.decode("utf8", errors="replace").lstrip())
        except (ValueError, RecursionError):
            continue
        if not isinstance(event, dict) or event.get("type") not in ("error", "turn.failed"):
            continue
        for obj in (event, event.get("error")):
            if isinstance(obj, str):
                yield obj
            if isinstance(obj, dict):
                for key in ("message", "code", "status", "status_code"):
                    if isinstance(obj.get(key), (str, int)):
                        # A count or an RPC code of 500 is not an HTTP response.
                        status = key in ("status", "status_code") and str(obj[key]) == "500"
                        yield "HTTP 500" if status else str(obj[key])
                for key in ("retry_after", "retry_after_seconds"):
                    if type(obj.get(key)) is int:
                        yield "Retry-After: " + str(obj[key])


def retry_minimum(diagnostic):
    """Round up rather than returning earlier than the service permits."""
    import math
    import time
    from email.utils import parsedate_to_datetime

    seconds = 0
    for match in re.finditer(r"\bretry[- ]after(?:[ \t]*:[ \t]*|[ \t]+)", diagnostic, re.I):
        value = diagnostic[match.end():match.end()+120].split("\n", 1)[0].strip()
        delay = re.match(r"(\d+)(?:\.(\d+))?(?=\s|$|[,;])", value)
        if delay:
            amount = int(delay[1]) + int(bool((delay[2] or "").strip("0")))
        else:
            try:
                date = parsedate_to_datetime(value)
                if date.tzinfo is None:
                    raise ValueError("missing timezone")
                amount = math.ceil(date.timestamp() - time.time())
            except (TypeError, ValueError, OSError, OverflowError):
                continue
        seconds = max(seconds, amount)
    return seconds


def preamble(target, out, *, eof):
    """Only the first two JSONL records can acknowledge a turn.

    EOF terminates a complete record; an arbitrary read boundary does not.
    Never interpret later agent output as a receipt.
    """
    first, sep, rest = bytes(out).partition(b"\n")
    if not sep and not eof:
        return
    try:
        head = parse(first)
        if not isinstance(head, dict) or head.get("type") != "thread.started":
            return
        recipient = head.get("thread_id")
        if not isinstance(recipient, str) or not ID.fullmatch(recipient):
            return
        if recipient.lower() != target.lower():
            return "wrong-target"
        second, sep, _ = rest.partition(b"\n")
        if not sep and not eof:
            return
        event = parse(second)
        if not isinstance(event, dict) or event.get("type") != "turn.started":
            return
        if "thread_id" in event:
            other = event["thread_id"]
            if not isinstance(other, str) or not ID.fullmatch(other):
                return
            if other.lower() != target.lower():
                return "wrong-target"
        return "accepted"
    except (ValueError, RecursionError):
        return


def different_address(record, target):
    """A complete top-level ID can disprove the address before the record ends.

    This parser can only stop a retry. Admission still requires two valid events.
    Skip strings and nested values rather than looking for text inside an error.
    """
    line = record.decode("utf8", errors="replace").lstrip()
    if not line.startswith("{"):
        return False
    decoder = json.JSONDecoder()

    def skip(pos):
        while pos < len(line) and line[pos] in " \t\r\n":
            pos += 1
        return pos

    pos = 1
    try:
        while pos < len(line):
            key, pos = decoder.raw_decode(line, skip(pos))
            pos = skip(pos)
            if not isinstance(key, str) or line[pos:pos+1] != ":":
                break
            value, pos = decoder.raw_decode(line, skip(pos+1))
            if (key == "thread_id" and isinstance(value, str) and ID.fullmatch(value)
                    and value.lower() != target.lower()):
                return True
            pos = skip(pos)
            if line[pos:pos+1] != ",":
                break
            pos += 1
    except (ValueError, RecursionError):
        pass
    return False


def stop_reason(errors, code):
    """Use fixed categories only. Never display exception text or thread data."""
    for pattern, name in (
        (r"\busage limit\b|\bquota\b|out of credits", "quota"),
        (r"could not resolve hostname|name or service not known|dns lookup", "dns"),
        (r"\b409\b|already (?:running|in progress)|\bconflict\b", "conflict"),
        (r"\b404\b|(?:thread|conversation|task) (?:was )?not found|no such thread", "target"),
        (r"\binternal server error\b", "server"),
        (r"timeout|timed out|deadline exceeded", "timeout"),
        (r"-32602\b|invalid (?:parameters|params)|bad request", "request"),
        (r"handshake|websocket|tls error", "handshake"),
        (r"turn submission|before retrying submission|turn/start|failed to start (?:a )?turn", "start"),
        (r"failed to resume|thread/resume|unable to resume", "resume"),
    ):
        if re.search(pattern, errors, re.I):
            return "stopped " + name
    return {255: "stopped transport", 126: "stopped command",
            127: "stopped command"}.get(code, "stopped")


def outcome(target, out, err, code, *, eof=True):
    start = preamble(target, out, eof=eof)
    if start:
        return start
    if any(different_address(line, target) for line in out.split(b"\n", 2)[:2]):
        return "wrong-target"
    diagnostic = "\n".join([err.decode("utf8", errors="replace"), *error_events(out)])
    errors = re.sub(r"\bretry[- ]after[ \t]*:?[ \t]*\d+\b", "", diagnostic, flags=re.I)
    if re.search(r"denied|forbidden|unauthori[sz]ed|not authori[sz]ed|not logged in|"
                 r"authentication failed|host key verification failed|host identification has changed|"
                 r"not (?:permitted|allowed)|(?:access|approval) refused|rejected|blocked by policy|"
                 r"(?:approval|permission|authentication) required|отклон|запрещ|\b(?:EPERM|EACCES)\b|"
                 r"\b40[13]\b", errors, re.I):
        return "denied"
    if "unexpected argument '--cloud'" in diagnostic:
        return "unsupported"
    wait = retry_minimum(diagnostic)
    if re.search(r"\bremote thread already has an active turn\b", diagnostic, re.I):
        status = "busy"
    elif re.search(r"connection (?:was )?(?:reset|closed|timed out|refused)|\bECONNREFUSED\b|"
                   r"broken pipe|network is unreachable|temporary failure", diagnostic, re.I):
        status = "disconnected"
    elif wait or re.search(r"\b(?:429|50[234]|rate limit|temporarily unavailable)\b|"
                           r"\bHTTP(?:/\d+(?:\.\d+)?)? 500\b|"
                           r"\b(?:(?:request|socket) (?:timeout|timed out)|ETIMEDOUT)\b",
                           diagnostic, re.I):
        status = "unknown"
    elif (code != 0 and diagnostic.strip()) or (code in (126, 127) and not out):
        return stop_reason(errors, code)
    else:
        status = "unknown"
    return status if not wait else f"{status} {wait}"


def observe(proc, target):
    # Only inspect the bounded preamble. After the two start events, drain
    # both descriptors without retaining the conversation or waiting to report.
    out, err = bytearray(), bytearray()
    admitted = clipped = False
    limit = 16384
    with selectors.DefaultSelector() as poll:
        poll.register(proc.stdout, selectors.EVENT_READ, out)
        poll.register(proc.stderr, selectors.EVENT_READ, err)
        while poll.get_map():
            for key, _ in poll.select():
                piece = os.read(key.fd, 65536)
                if not piece:
                    poll.unregister(key.fd)
                if admitted:
                    continue
                if key.data is out:
                    left = limit - len(out)
                    if len(piece) > left:
                        clipped = True
                    out.extend(piece[:left])
                    # A record cut at the memory limit is not a real EOF.
                    eof = not piece and not clipped
                    if (eof or b"\n" in piece[:left]) and preamble(target, out, eof=eof) == "accepted":
                        admitted = True
                        print("accepted", flush=True)
                        out.clear()
                        err.clear()
                else:
                    err.extend(piece)
                    if len(err) > limit:
                        del err[limit//2:-limit//2]
    code = proc.wait()
    return "accepted" if admitted else outcome(target, out, err, code, eof=not clipped)


def checked_profile(args):
    """Trusted execution arguments, separate from the request and its links."""
    if not isinstance(args, (tuple, list)) or len(args) != 3 or not all(isinstance(x, str) for x in args):
        raise ValueError("expected configuration, alias and CLI")
    config, alias, cli = args
    def path(value):
        return (re.fullmatch(r"(?:/[A-Za-z0-9._-]+)+", value) and
                not any(part in (".", "..") for part in value.split("/")))
    if (not path(config) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", alias)
            or not (cli == "codex" or (path(cli) and cli.endswith("/codex")))):
        raise ValueError("invalid profile")
    return config, alias, cli


def send(fields, profile):
    data = format_message(fields).encode("utf-8")
    target = fields["thread"]
    # SSH joins its trailing arguments. Only a validated UUID can vary.
    command = ["ssh", "-T", "-F", *checked_profile(profile), "exec", "--skip-git-repo-check",
               "resume", "--cloud", "--json", target, "-"]
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE) as proc:
        try:
            with proc.stdin:
                proc.stdin.write(data)
        except BrokenPipeError:
            pass  # still distinguish an explicit refusal from an interruption
        return observe(proc, target)


def main():
    if not sys.stdin.isatty():
        return "invalid"
    profile = checked_profile(sys.argv[1:])
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return send(parse(getpass.getpass("Сообщение в рабочий чат: ")), profile)


if __name__ == "__main__":
    try:
        status = main()
    except (EOFError, ValueError, RecursionError, getpass.GetPassWarning):
        status = "invalid"
    except PermissionError:
        status = "denied"
    except OSError:
        status = "stopped local"
    if status != "accepted":
        print(status)
        sys.exit(1)
