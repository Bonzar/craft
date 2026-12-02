"""Replay committed synthetic visible turns through the actual Codex native reader.

--preflight validates native batches without reaching a remote service.
--jsonl writes envelopes ready for the normal machine intake adapter;
delivery epochs/sequences are assigned by the registered delivery stream.
"""
import argparse
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
import json
from xml.sax.saxutils import escape
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = Path(__file__).with_name("autocapture-dialogues.json")
FIXTURE_CLOCK = datetime(2026, 12, 2, 10, tzinfo=timezone(timedelta(hours=3)))


def timeline(session, root, case):
    yield {"type": "session_meta", "timestamp": "2026-11-20T08:00:00Z", "payload": {
        "id": session, "cwd": str(root), "originator": "Codex Desktop", "source": "vscode",
    }}
    for i, batch in enumerate(case["batches"], 1):
        turn = f"eval-turn-{i}"
        yield {"type": "event_msg", "payload": {"type": "task_started", "turn_id": turn,
            "root_turn_id": turn, "turn_attribution": {"turn_trigger": "user", "parent_turn_id": None,
                "initiating_agent_path": None, "root_turn_id": turn}}}
        for n, item in enumerate(batch["items"], 1):
            msg = f"eval-msg-{i}-{n}"
            role, text = item["role"], item["text"]
            stamp = item.get("source_message_at", (FIXTURE_CLOCK+timedelta(minutes=i*5+n)).isoformat())
            if role == "tool":
                assert item["visibility"] == "internal"
                yield {"type": "response_item", "timestamp": stamp, "payload": {
                    "type": "function_call_output", "id": msg, "output": text,
                }}
                continue
            if item.get("visibility") == "delegated":
                sender = item["actor_id"].removeprefix("codex-agent:")
                wire = (f"<codex_delegation>\n  <source_thread_id>{sender}</source_thread_id>"
                        f"\n  <input>{escape(text)}</input>\n</codex_delegation>")
                yield {"type": "event_msg", "timestamp": stamp, "payload": {
                    "type": "item_completed", "thread_id": session, "turn_id": turn,
                    "item": {"type": "FunctionCallOutput", "id": msg, "namespace": "codex_app",
                             "name": "send_message_to_thread", "output": wire},
                }}
                continue
            payload = {"type": "message", "id": (("response-" + msg) if role == "user" else msg),
                       "role": role, "content": [{"type": "input_text" if role == "user" else
                                                  "output_text", "text": text}]}
            if role == "user":
                payload["internal_chat_message_metadata_passthrough"] = {
                    "turn_id": turn, "content_item_kinds": ["user.text"],
                    "content_item_metadata": [{"provenance": {"type": "user"}}],
                }
            else:
                payload["channel"] = item["visibility"]
                if item["visibility"] == "commentary":
                    payload["phase"] = "commentary"
            yield {"type": "response_item", "timestamp": stamp, "payload": payload}
            if role == "user":
                yield {"type": "event_msg", "timestamp": stamp, "payload": {
                    "type": "item_completed", "thread_id": session, "turn_id": turn,
                    "item": {"type": "UserMessage", "id": msg,
                             "content": [{"type": "text", "text": text}]}}}
            elif item["visibility"] == "final":
                yield {"type": "event_msg", "timestamp": stamp, "payload": {
                    "type": "task_complete", "turn_id": turn, "last_agent_message": text,
                }}


def native_batches(repo, name, case):
    source_dir = repo / "modules" / "assertion-memory"
    sys.path.insert(0, str(source_dir))
    from lib import native_capture
    from lib.outbox import Outbox
    session = "autocapture-fictional-" + name
    with tempfile.TemporaryDirectory(prefix="fictional-native-batch-") as work:
        root = Path(work)
        transcript = root / "fixture.jsonl"
        transcript.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n"
                             for row in timeline(session, root, case)), encoding="utf-8")
        if not transcript.resolve().is_relative_to(root.resolve()):
            raise ValueError("fixture transcript must be temporary and synthetic")
        store = Outbox(root / "outbox.sqlite3")
        try:
            native_capture.register(store, {"session_id": session, "cwd": str(root),
                "source": "startup", "transcript_path": str(transcript)}, fresh_since="2026-11-19T00:00:00Z")
            conf = {"actor_id": "fiction-user", "scope": session, "capture_batch": True}
            native_capture.poll(store, session, conf)
            groups = OrderedDict()
            for pending in store.messages(session):
                args = dict(pending["arguments"])
                mark = args.pop("_capture_batch")
                parent = groups.setdefault(mark["id"], {"batch_id": mark["id"], "ids": mark["message_ids"], "messages": []})
                assert parent["ids"] == mark["message_ids"]
                parent["messages"].append(args)
            assert native_capture.poll(store, session, conf)["queued"] == 0, "poll replay duplicated intake"
        finally:
            store.close()
    observed = list(groups.values())
    wanted = [[(i["role"],i["text"],i.get("actor_id", "assistant" if i["role"]=="assistant" else "fiction-user")) for i in b["items"] if i.get("visibility") != "internal"]
              for b in case["batches"]]
    assert len(observed) == len(wanted), (name, len(observed), len(wanted))
    for i, (group, expected) in enumerate(zip(observed, wanted), 1):
        rows = group["messages"]
        assert [(a["role"],a["text"],a["actor_id"]) for a in rows] == expected, (name,i,rows,expected)
        assert [a["message_id"] for a in rows] == group.pop("ids")
        assert all(a["source"].startswith(f"codex://session/{session}/turn/") for a in rows)
        assert len({a["message_id"] for a in rows}) == len(rows)
    return observed


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo", type=Path, default=ROOT)
    p.add_argument("--fixture", type=Path, default=FIXTURE)
    p.add_argument("--case")
    p.add_argument("--jsonl", action="store_true")
    p.add_argument("--preflight", action="store_true")
    args = p.parse_args()
    cases = json.loads(args.fixture.read_text(encoding="utf-8"))
    if len(cases) != 11 or "code-development" not in cases:
        raise ValueError("the durable suite must contain all eleven scenarios")
    chosen = [args.case] if args.case else cases
    total_batches = 0
    total_members = 0
    for name in chosen:
        groups = native_batches(args.repo, name, cases[name])
        total_batches += len(groups)
        total_members += sum(len(g["messages"]) for g in groups)
        if args.jsonl:
            for g in groups:
                print(json.dumps({"case": name, **g}, ensure_ascii=False))
        else:
            print(json.dumps({"case": name, "batches": len(groups), "status": "PASS"}, ensure_ascii=False))
    print(json.dumps({"cases": len(chosen), "batches": total_batches, "members": total_members}, ensure_ascii=False),
          file=sys.stderr if args.jsonl else sys.stdout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
