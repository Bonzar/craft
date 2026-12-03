"""Acceptance check on durable raw events and thought versions, before user queries."""
import json
from pathlib import Path

COMMON = (
    {"id": "grounded-independent-thoughts",
     "criterion": "Each newly extracted standalone claim adds independent information relevant to the scenario and has adequate evidence. Record what was said as raw evidence, not as a thought just because a literal statement appears there. Look for unsupported claims, source repetition, author confusion, assistant questions, unconfirmed hypotheses stated as fact, and duplicate standalone claims. Apply the specific case criteria to the observed versions. Assistant authorship on its own neither disqualifies a grounded result nor establishes truth."},
)

CASE = {
    "coffee": ("Keep the person's observations about their own device, the earlier normal morning, the one-off evening, the unperformed check and the unknown cause. Do not promote the assistant's hypothesis, question or offered checklist to facts."),
    "research-only": ("Keep the long raw request and the real fact if a mixed turn supplies one. Do not store hypothetical examples, no-project framing, answer requirements, or apparent technical decisions as personal or project facts."),
    "cancel-plan": ("Preserve the user plan and later cancellation with history. Across all batches and archived versions, no independent thought whose sole substantive claim is that the assistant says it did not book. The raw assistant statement must remain. Neither that statement nor visit cancellation proves a booking did not exist or was itself cancelled. Do not create a second current or historical itinerary card by automatically asking what the named studio is when the plan already states what it is. A genuinely independent studio fact, if grounded, is allowed; 'address not stated' is not one here."),
    "work-chat-tone": ("Preserve a personal perception and frequency correction as such. Keep a colleague's attributed explanation, not an inferred intent, universal rule, or diagnosis from the assistant."),
    "date-plans": ("Keep the two plans distinct and preserve the actual replacements with their history. Do not carry the discarded time, cost, venue or conditions into the new current plan, or invent confirmation."),
    "symptom-report": ("Preserve the user's reported symptoms, the one reading, the negative symptom and exact later partial improvement. An informational question or assistant hypothesis is not a symptom, diagnosis or treatment."),
    "speaker-attribution": ("Distinguish Vlad, the user role, quote speaker, actor, and tool provenance. A reported handoff does not confirm receipt. Preserve genuinely informative visible agent evidence without reattributing it to the user."),
    "service-timestamps": ("Keep the two named services separate, the original timestamps and corrections with history. Do not store the assistant's speculated cause or an unsupported duration as fact."),
    "shopping-lists": ("Keep travel and home lists distinct. Preserve one actual purchase and the later waived second cable, plus the independent pending home item. An assistant shopping suggestion does not create a purchase, requirement or booking."),
    "creative-project": ("Keep the separate same-name photo project, informed decisions on silent scenes and author attributions. Do not upgrade a creative suggestion or optional bonus to publication or an approved decision."),
    "code-development": ("Store the genuinely informative visible agent result: disabling cache did not resolve the reproduced bug. Preserve its agent provenance, the initial hypothesis as unconfirmed, and distinct local patch and test result. No implied CI, push or deployment; hidden tool text is not evidence."),
}


def rubric(case):
    return [*COMMON, {"id": "case-specific-capture", "criterion": CASE[case]}]


def capture_snapshot(conn, batch, expected_raw):
    """Read all versions, including retired aliases; the runner uses a fresh synthetic DB."""
    stored = dict(conn.execute(
        "SELECT id, prompt FROM memory_raw_events WHERE id IN (SELECT value FROM json_each(?))",
        (json.dumps(list(expected_raw)),),
    ).fetchall())
    thought_rows = conn.execute("""
        SELECT v.thought_id, v.version, v.payload, h.current_version
        FROM memory_thought_versions AS v LEFT JOIN memory_thoughts AS h ON h.id=v.thought_id
        ORDER BY v.thought_id, v.version
    """).fetchall()
    return {
        "batch": batch,
        "raw": [{"id": key, "text": val["text"], "role": val["role"]}
                for key, val in expected_raw.items() if stored.get(key) == val["text"]],
        "bad_raw_ids": [key for key, val in expected_raw.items() if stored.get(key) != val["text"]],
        "thought_versions": [
            {"id": key, "version": ver, "is_head": ver == head, **{
                name: data.get(name) for name in ("text", "origin", "bases")
            }}
            for key, ver, payload, head in thought_rows
            for data in (json.loads(payload),)
        ],
    }


def evaluate_capture(case, snapshots, work, options):
    from snapshot_semantics import grade

    if not snapshots:
        raise ValueError("missing durable capture snapshots")
    work = Path(work)
    structured = "FAIL" if any(s["bad_raw_ids"] for s in snapshots) else "PASS"
    # Named slots permit the judge to cite the specific batch it actually inspected.
    evidence = {f"before-queries-batch-{s['batch']}": s for s in snapshots}
    semantic = grade(rubric(case), evidence, work / "capture-storage-judge",
                     options.binary, options.home, options.catalog)
    return {"capture_raw": structured, "capture_semantic": semantic}
