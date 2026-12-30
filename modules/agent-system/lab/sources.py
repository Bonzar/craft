"""Obtain real service-generated test records without opening an IP port.

All users, rooms, resources and credentials are disposable. This provides no
delivery or task processing. See README.md for what each value can prove.
"""
import argparse
import base64
import contextlib
import datetime as dt
import hashlib
import hmac
import http.client
import io
import json
import multiprocessing
import os
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import quote
from wsgiref.util import setup_testing_defaults
from xml.etree import ElementTree


def require(ok, what):
    if not ok:
        raise RuntimeError(what)


def private_env(root):
    return {"PATH": os.defpath, "HOME": str(root), "LANG": "C.UTF-8",
            "TMPDIR": str(root), "TZ": "UTC"}


class LocalConnection(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("test.invalid", timeout=10)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


# Detect accidental use of an IP endpoint in the trusted Python packages.
# The actual listener is a private Unix socket. No DNS or federation is needed.
HOMESERVER = """
import runpy, socket, sys
def offline(event, args):
    if event in ('socket.bind', 'socket.connect', 'socket.sendto') and args[0].family != socket.AF_UNIX:
        raise PermissionError('unexpected IP socket')
sys.addaudithook(offline)
runpy.run_module('synapse.app.homeserver', run_name='__main__')
"""


class Chat:
    def __init__(self, root):
        self.root = root
        self.path = str(root / "matrix.sock")
        self.secret = secrets.token_urlsafe(32)
        self.command = [sys.executable, "-IB", "-c", HOMESERVER, "-c", "homeserver.yaml"]
        config = {
            "server_name": "test.invalid", "report_stats": False,
            "pid_file": "homeserver.pid",
            "database": {"name": "sqlite3", "args": {"database": "messages.db"}},
            "listeners": [{"path": self.path, "mode": 0o600, "type": "http",
                           "x_forwarded": True, "resources": [{"names": ["client"]}]}],
            "enable_registration": False, "enable_metrics": False,
            "trusted_key_servers": [], "federation_domain_whitelist": [],
            "allow_public_rooms_over_federation": False,
            "url_preview_enabled": False, "enable_media_repo": False,
            "registration_shared_secret": self.secret, "signing_key_path": "test.signing.key",
            "macaroon_secret_key": secrets.token_urlsafe(32),
            "form_secret": secrets.token_urlsafe(32),
            "media_store_path": "media", "enable_room_list_search": False,
        }
        (root / "homeserver.yaml").write_text(json.dumps(config), encoding="utf-8")
        init = subprocess.run([*self.command, "--generate-keys"], cwd=root,
                              env=private_env(root), stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=45)
        require(init.returncode == 0, "local server setup failed")

    @contextlib.contextmanager
    def active(self):
        task = subprocess.Popen(self.command, cwd=self.root, env=private_env(self.root),
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 40
            while time.monotonic() < deadline:
                require(task.poll() is None, "local homeserver unavailable")
                try:
                    if self.call("GET", "/_matrix/client/versions").get("versions"):
                        break
                except (FileNotFoundError, ConnectionRefusedError):
                    time.sleep(0.1)
            else:
                raise RuntimeError("local homeserver startup deadline")
            yield self
        finally:
            if task.poll() is None:
                task.terminate()
                try:
                    task.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    task.kill()
                    task.wait()

    def call(self, method, path, data=None, token=None):
        headers = {"Content-Type": "application/json", "X-Forwarded-For": "127.0.0.1"}
        if token:
            headers["Authorization"] = "Bearer " + token
        with contextlib.closing(LocalConnection(self.path)) as client:
            client.request(method, path, None if data is None else json.dumps(data), headers)
            resp = client.getresponse()
            require(resp.status == 200, f"local homeserver HTTP {resp.status}")
            return json.load(resp)

    def account(self, name):
        path = "/_synapse/admin/v1/register"
        nonce = self.call("GET", path)["nonce"]
        password = secrets.token_urlsafe(36)
        # Synapse's shared-secret registration protocol for non-admin accounts.
        payload = "\0".join([nonce, name, password, "notadmin"]).encode()
        mac = hmac.new(self.secret.encode(), payload, hashlib.sha1).hexdigest()
        result = self.call("POST", path, {"username": name, "password": password,
                                          "admin": False, "nonce": nonce, "mac": mac})
        return result["user_id"], result["access_token"]

    def request(self, token, method, *parts, data=None):
        path = "/_matrix/client/v3/" + "/".join(quote(p, safe="") for p in parts)
        return self.call(method, path, data, token)


def event_record(event, room, sender, event_id, content):
    require(event["room_id"] == room and event["sender"] == sender
            and event["event_id"] == event_id and event["type"] == "m.room.message"
            and event["content"] == content, "unexpected source event")
    stamp = event["origin_server_ts"]
    require(type(stamp) is int and stamp > 0, "no source clock")
    instant = dt.datetime(1970, 1, 1, tzinfo=dt.UTC) + dt.timedelta(milliseconds=stamp)
    return {"room_id": room, "event_id": event_id, "origin_server_ts": stamp,
            "origin_utc": instant.isoformat(timespec="milliseconds"),
            "observed_utc": dt.datetime.now(dt.UTC).isoformat(timespec="milliseconds")}


def chat_sample(root):
    server = Chat(root)
    body = {"msgtype": "m.text", "body": "Example"}
    tx = [secrets.token_hex(16) for _ in range(2)]
    rooms = []

    def exchange(i):
        room = rooms[i]
        result = server.request(writer, "PUT", "rooms", room, "send", "m.room.message",
                                tx[i], data=body)
        eid = result["event_id"]
        event = server.request(reader, "GET", "rooms", room, "event", eid)
        return event_record(event, room, sender, eid, body)

    with server.active():
        sender, writer = server.account("speaker")
        recipient, reader = server.account("reader")
        for _ in range(2):
            room = server.request(writer, "POST", "createRoom", data={
                "preset": "private_chat", "creation_content": {"m.federate": False},
                "invite": [recipient]})["room_id"]
            server.request(reader, "POST", "rooms", room, "join", data={})
            rooms.append(room)
        before = [exchange(0), exchange(1)]
    # Repeat the same transport transactions through the API in reverse order.
    with server.active():
        replay = [exchange(1), exchange(0)]
    verify_chat(before, replay)
    return {"first": before, "replay": replay}


def verify_chat(before, replay):
    def keys(rows):
        return {(r["room_id"], r["event_id"], r["origin_server_ts"]) for r in rows}

    require(len(before) == len(replay) == 2 and keys(before) == keys(replay), "unstable source")
    for field in ("room_id", "event_id"):
        require(len({r[field] for r in before if r[field]}) == 2, "ambiguous source")


# Import a new collection with no UID, links, dates of receipt or instance keys.
# Radicale supplies UIDs on collection import and derives instances on expand.
ICAL = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Test//Private//EN
BEGIN:VEVENT
DTSTAMP:20250101T000000Z
DTSTART:20300403T100000Z
DTEND:20300403T110000Z
SUMMARY:Example
RRULE:FREQ=DAILY;COUNT=2
END:VEVENT
BEGIN:VTODO
DTSTAMP:20250101T000000Z
SUMMARY:Example
END:VTODO
END:VCALENDAR
""".replace("\n", "\r\n").encode()
QUERY = b"""<c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
<d:prop><c:calendar-data><c:expand start="20300401T000000Z" end="20300406T000000Z"/></c:calendar-data></d:prop>
<c:filter><c:comp-filter name="VCALENDAR"/></c:filter></c:calendar-query>"""


def calendar_request(password, method, data, expected):
    import radicale

    env = {}
    setup_testing_defaults(env)
    env.update({
        "REQUEST_METHOD": method, "PATH_INFO": "/sample/events/", "HTTP_DEPTH": "1",
        "REMOTE_ADDR": "127.0.0.1", "RADICALE_CONFIG": str(Path("config").absolute()),
        "HTTP_AUTHORIZATION": "Basic " + base64.b64encode(("sample:" + password).encode()).decode(),
        "CONTENT_TYPE": "text/calendar; charset=utf-8" if method == "PUT" else "application/xml",
        "CONTENT_LENGTH": str(len(data)), "wsgi.input": io.BytesIO(data), "wsgi.errors": io.StringIO(),
    })
    codes = []

    def start(status, headers, exc_info=None):
        codes.append(int(status.split(" ")[0]))

    result = b"".join(radicale.application(env, start))
    require(codes == [expected], "local CalDAV " + method + " failed")
    return result


def read_calendar(root, password, new, pipe):
    # A fresh WSGI process for each read. Only this process sees the settings.
    os.chdir(root)
    os.environ.clear()
    os.environ.update(private_env(root))
    from icalendar import Calendar

    with contextlib.redirect_stderr(io.StringIO()):
        if new:
            calendar_request(password, "PUT", ICAL, 201)
        xml = calendar_request(password, "REPORT", QUERY, 207)
    events, tasks = [], []
    for item in ElementTree.fromstring(xml).iter("{urn:ietf:params:xml:ns:caldav}calendar-data"):
        calendar = Calendar.from_ical(item.text)
        for e in calendar.walk("VEVENT"):
            events.append({"uid": str(e["UID"]), "recurrence_id": e.decoded("RECURRENCE-ID").isoformat()})
        for todo in calendar.walk("VTODO"):
            tasks.append(str(todo["UID"]))
    pipe.send({"events": sorted(events, key=lambda e: e["recurrence_id"]), "tasks": tasks})
    pipe.close()


def verify_calendar(first, again):
    require(first == again, "unstable calendar")
    events, tasks = first["events"], first["tasks"]
    require(len(tasks) == 1 and tasks[0] and len(events) == 2, "wrong calendar resources")
    require(events[0]["uid"] and events[0]["uid"] == events[1]["uid"] != tasks[0],
            "ambiguous series")
    try:
        instants = [dt.datetime.fromisoformat(e["recurrence_id"]) for e in events]
    except (TypeError, ValueError) as exc:
        raise RuntimeError("invalid calendar occurrence") from exc
    require(all(t.utcoffset() is not None for t in instants)
            and len({t.astimezone(dt.UTC) for t in instants}) == 2, "ambiguous occurrence")


def calendar_sample(root):
    import bcrypt

    password = secrets.token_urlsafe(24)
    (root / "accounts").write_bytes(b"sample:" + bcrypt.hashpw(password.encode(), bcrypt.gensalt()) + b"\n")
    (root / "config").write_text(
        "[auth]\ntype = htpasswd\nhtpasswd_filename = accounts\nhtpasswd_encryption = bcrypt\n"
        "[rights]\ntype = owner_only\n[storage]\nfilesystem_folder = store\n[logging]\nlevel = error\n",
        encoding="utf-8")

    def capture(new):
        ctx = multiprocessing.get_context("spawn")
        reader, writer = ctx.Pipe(duplex=False)
        proc = ctx.Process(target=read_calendar, args=(root, password, new, writer))
        with reader, writer:
            proc.start()
            try:
                proc.join(30)
                require(proc.exitcode == 0 and reader.poll(), "calendar worker unavailable")
                return reader.recv()
            finally:
                if proc.is_alive():
                    proc.kill()
                    proc.join()
                proc.close()

    before = capture(True)
    after = capture(False)
    verify_calendar(before, after)
    return {"first": before, "replay": after}


def interrupted(signum, frame):
    # Unwind context managers on a normal stop, including the server subprocess.
    raise SystemExit(128 + signum)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample", action="store_true", help="print disposable test identifiers and times")
    args = parser.parse_args()
    os.umask(0o077)
    signal.signal(signal.SIGTERM, interrupted)
    with tempfile.TemporaryDirectory(prefix="lab-") as name:
        root = Path(name).resolve()
        for folder in ("calendar", "chat"):
            (root / folder).mkdir(mode=0o700)
        calendar = calendar_sample(root / "calendar")
        chat = chat_sample(root / "chat")
    result = {"chat": chat, "calendar": calendar}
    if args.sample:
        print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    else:
        print("Two private rooms, two stable events and two calendar occurrences. One unlinked test task.")


if __name__ == "__main__":
    main()
