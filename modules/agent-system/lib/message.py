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


def observe(proc, target):
    # Never log the conversation. Match just the ordered, target-bound prefix.
    header = b'{"type":"thread.started","thread_id":"' + target.encode("ascii") + b'"}\n'
    begin = header + b'{"type":"turn.started"}\n'
    out, err = bytearray(), bytearray()
    admitted = False
    with selectors.DefaultSelector() as poll:
        poll.register(proc.stdout, selectors.EVENT_READ, out)
        poll.register(proc.stderr, selectors.EVENT_READ, err)
        while poll.get_map():
            for key, _ in poll.select():
                piece = os.read(key.fd, 65536)
                if not piece:
                    poll.unregister(key.fd)
                elif admitted:
                    continue  # drain to EOF without closing the CLI mid-turn
                elif key.data is out:
                    out.extend(piece[:len(begin) - len(out)])
                    if out == begin:
                        admitted = True
                        print("accepted", flush=True)
                else:
                    err.extend(piece[-2048:])
                    del err[:-2048]
    code = proc.wait()
    if admitted:
        return "accepted"
    if out.startswith(b'{"type":"thread.started","thread_id":"') and not out.startswith(header):
        return "wrong-target"
    if re.search(rb"denied|forbidden|unauthori[sz]ed|not authorized|not logged in|"
                 rb"authentication failed|host key verification failed|host identification has changed|"
                 rb"\b40[13]\b", err, re.I):
        return "denied"
    if not out and b"unexpected argument '--cloud'" in err:
        return "unsupported"
    if not out and code == 1 and err.splitlines()[-1:] == [b"Error: remote thread already has an active turn"]:
        return "busy"
    if code == 255 and re.search(rb"connection (reset|closed|timed out|refused)|"
                                 rb"broken pipe|network is unreachable|temporary failure", err, re.I):
        return "disconnected"
    if not out and err.strip() and code != 0:
        return "stopped"
    return "unknown"


def send(fields):
    data = format_message(fields).encode("utf-8")
    target = fields["thread"]
    # SSH joins its trailing arguments. Only a validated UUID can vary.
    command = ["ssh", "-T", "-F", "/workspace/.craft-ssh/config", "craft-vm",
               "/usr/local/bin/codex", "exec", "--skip-git-repo-check",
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
    if len(sys.argv) != 1 or not sys.stdin.isatty():
        return "invalid"
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return send(parse(getpass.getpass("Сообщение в рабочий чат: ")))


if __name__ == "__main__":
    try:
        status = main()
    except (EOFError, ValueError, RecursionError, getpass.GetPassWarning):
        status = "invalid"
    except OSError:
        status = "stopped"
    if status != "accepted":
        print(status)
        sys.exit(1)
