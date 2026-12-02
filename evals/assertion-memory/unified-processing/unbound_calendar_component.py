"""Isolated real-model eval for a standalone calendar question and exact evidence."""
import argparse
import json
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from prototypes.assertion_memory.capture_question_research import answer_with_research
from prototypes.assertion_memory.frozen_craft_runner import serve_cycle
from prototypes.assertion_memory.mcp_server import ServiceConfig
from prototypes.assertion_memory.model import SemanticUnavailable
from prototypes.assertion_memory.storage import MemoryStore
from prototypes.assertion_memory.thought_engine import ThoughtEngine
from prototypes.assertion_memory.thought_selection import ThoughtSelection

SCOPE = "fictitious-date-standalone"
SUBJECT = "кофемолка «Искра»"
OBSERVATIONS = [
    (SCOPE, "2026-12-02", "мелким"),
    (SCOPE, "2026-12-03", "крупным"),
    ("fictitious-distractor-scope", "2026-12-02", "равномерным"),
]


def seed(service):
    expected = {}
    for n, (scope, day, outcome) in enumerate(OBSERVATIONS):
        source = f"Утром на кофемолке «Искра» на делении 4 помол оказался слишком {outcome}."
        event = service.capture_message(
            scope, f"fixture-message-{n}", "synthetic-eval-user", "user", source,
            n, f"urn:eval:date-standalone:{n}", scope,
            source_message_at=f"{day}T15:10:00+00:00", timezone="Europe/Moscow",
        )["event"]["id"]
        card = service.thoughts.publish(
            source, origin={"kind": "source_interpretation", "event_id": event,
                            "scope": scope, "session_id": scope, "role": "user"},
            bases=[{"event_id": event, "meaning": source, "span": {"start": 0, "end": len(source)}}],
            metadata={"verification": "accepted", "protocol": "unified-thought-v1",
                      "event_time": {"date": day, "time": None, "timezone": "Europe/Moscow",
                                     "part_of_day": "morning"}},
        )
        expected[(scope, day)] = (card.id, event)
    return expected


def scenario(db_path, binary, home, catalog, cwd, day):
    stats = {"tool_results": [], "operations": [], "turn_ids": {}}
    with MemoryStore(str(db_path)) as store:
        service = ServiceConfig(str(db_path), "none").service(store)
        cards = seed(service)
        selection = ThoughtSelection(service.thoughts, scope=SCOPE, agent_bound=True,
                                     lexical_retrieval=service.engine.retrieval)
        want_card, want_raw = cards[(SCOPE, day)]
        assert want_card in {t.id for t in selection.list_thoughts()}
        distractor, distractor_raw = cards[("fictitious-distractor-scope", "2026-12-02")]
        assert selection.get(distractor) is None and not selection.permits_capture_event(distractor_raw)
        engine = ThoughtEngine(selection, service.engine.model, service.engine.candidates,
                               retrieval=service.engine.retrieval)
        q = f"Каким оказался помол на кофемолке «Искра» на делении 4 утром {int(day[-2:])} декабря 2026 года?"
        try:
            answer = answer_with_research(engine, q,
                lambda: serve_cycle(binary, home, cwd, stats, stock_catalog=catalog),
                session_id=None, source_event_id=None)
        except SemanticUnavailable as exc:
            return {"date": day, "status": "FAIL", "why": str(exc), "operations": stats["operations"]}
        except Exception as exc:
            return {"date": day, "status": "ERROR", "why": type(exc).__name__,
                    "operations": stats["operations"]}
        words = {"2026-12-02": ("мелк", "крупн"), "2026-12-03": ("крупн", "мелк")}
        yes, no = words[day]
        text = answer.text.casefold()
        basis = {b.get("thought_id") for b in answer.bases if "thought_id" in b}
        raw = {b.get("event_id") for b in answer.bases if "event_id" in b}
        checks = {
            "answer": yes in text and no not in text and "равномерн" not in text,
            "date_ground": (answer.id == want_card or want_card in basis) and basis <= {want_card}
                           and raw <= {want_raw},
            "independent_review": any(x[0] == "reviewer" for x in stats["operations"]),
        }
        return {"date": day, "status": "PASS" if all(checks.values()) else "FAIL",
                "answer": answer.text, "checks": checks, "operations": stats["operations"]}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("binary", "home", "catalog"):
        p.add_argument("--" + name, required=True, type=Path)
    p.add_argument("--repeat", type=int, default=1)
    a = p.parse_args()
    if a.repeat < 1:
        p.error("positive repeat required")
    paths = [getattr(a, name).resolve() for name in ("binary", "home", "catalog")]
    runs = []
    with tempfile.TemporaryDirectory(prefix="craft-unbound-date-") as tmp:
        root = Path(tmp)
        cwd = root / "work"
        cwd.mkdir()
        for n in range(a.repeat):
            for day in ("2026-12-02", "2026-12-03"):
                row = scenario(root / f"{n}-{day}.sqlite", *paths, cwd, day)
                runs.append(row)
                print(json.dumps(row, ensure_ascii=False), flush=True)
    statuses = {row["status"] for row in runs}
    return 2 if "ERROR" in statuses else 1 if "FAIL" in statuses else 0


if __name__ == "__main__":
    raise SystemExit(main())
