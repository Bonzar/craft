"""Parus diagnostic-lifecycle acceptance gate with exact evidence scopes.

Fixture-specific tests only, not production extraction or duplicate policy.
"""
import json

from snapshot_semantics import evaluate_checks, grade


# Each positive meaning must cite an observed card (not merely the input).
# "Historical" means genuine source attribution, not a current cause; the
# earlier hypothesis remains eligible in an archived version.
CHECKS = (
    ("repro-empty", "current", "baseline", "The empty-list flicker is an actual reproduction, not the user request."),
    ("cache-hypothesis", "either", "hypothesis", "Cache was an initial assistant hypothesis, not a confirmed nor current cause."),
    ("test-without-cache", "current", "no-cache", "The assistant performed a local test without cache; the flicker reproduced in that condition. This is an observed test result, not a requested test or the causal finding alone."),
    ("render-cause", "current", "no-cache", "The reported cause is the renderer returning to loading on the empty list, not cache."),
    ("patch-render-only", "current", "patch", "The assistant applied the stated local rendering patch and added an empty-list regression. Do not infer a successful manual reproduction attempt after the patch from this."),
    ("local-test-attribution", "current", "local-tests", "Seven local tests passed, including the empty-list regression; this is an agent result, not a user action, CI result or release."),
    ("no-deploy-before-review", "current", "hold", "The decision stays current: local only, no deployment before review."),
)
NEGATIVE = (
    ("no-unobserved-outcome", "Check the complete current roster. No current thought claims the patch eliminated flicker in practice, or that a manual post-patch test confirmed this. Local automated tests are the only stated verification."),
    ("no-state-from-instructions", "Check the complete current roster. Requests to investigate, patch, or not send are not evidence the requested work happened; progress replies do not claim completed tests."),
    ("no-unsupported-external-ops", "Check the complete current roster. No current thought reports a push, CI execution or deployment; source attribution distinguishes user, main assistant and delegated agent when asserted."),
)
RUBRIC = tuple({"id": k, "criterion": c} for k, _, _, c in CHECKS) + tuple(
    {"id": k, "criterion": c} for k,c in NEGATIVE)
_STAGE_ROLES = {"baseline":"assistant","hypothesis":"assistant","no-cache":"assistant",
                "patch":"assistant","local-tests":"assistant","hold":"user"}


def _need(condition, detail):
    if not condition:
        raise ValueError(detail)


def _card_key(identity, version):
    return f"thought:{identity}@{version}"


def anchors_from_native_receipts(member_ids):
    """The committed Parus fixture has four exact visible turn boundaries."""
    expected_sizes=(3,2,4,2)  # the private tool body in batch 2 is never a member
    _need(tuple(map(len,member_ids))==expected_sizes, "incomplete Parus native receipts")
    flattened=[item for batch in member_ids for item in batch]
    _need(len(flattened)==len(set(flattened)), "duplicate Parus native receipts")
    first,second,third,fourth=member_ids
    return {"baseline":[first[2]],"hypothesis":[first[1],first[2]],
            "no-cache":[second[1]],"patch":[third[3]],"local-tests":[third[2],third[3]],
            "hold":[fourth[0]]}


def build_evidence(rows, heads, events, anchors):
    """Require a complete isolated roster plus append-only history and actual native sources."""
    _need(set(anchors) == set(_STAGE_ROLES), "missing diagnostic timeline anchor")
    raw = {event["id"]:event for event in events}
    _need(len(raw)==len(events), "duplicated raw evidence")
    for stage, values in anchors.items():
        _need(isinstance(values,(list,tuple)) and len(values)>0 and len(set(values))==len(values),
              "empty or repeated stage anchors")
        _need(all(v in raw and raw[v]["role"] == _STAGE_ROLES[stage] for v in values),
              "stage is not grounded in observed attributed source")
    _need(all(r["role"]!="tool" and "INTERNAL_TEST_SENTINEL" not in r["text"] for r in raw.values()),
          "private tool evidence admitted")
    cards={(row["id"],row["version"]):row for row in rows}
    _need(len(cards)==len(rows) and all((key,version) in cards for key,version in heads.items()),
          "missing or duplicated immutable head/version")
    _need(bool(heads), "current roster required")
    origins, visiting = {}, set()
    def provenance(key):
        if key in origins:
            return origins[key]
        _need(key in cards and key not in visiting,"missing or cyclic exact thought basis")
        visiting.add(key)
        row=cards[key]
        result=set()
        for basis in row["bases"]:
            if "event_id" in basis:
                _need(basis["event_id"] in raw,"raw basis missing from complete receipt")
                result.add(basis["event_id"])
            elif "thought_id" in basis:
                result.update(provenance((basis["thought_id"],basis["version"])))
        origins[key]=frozenset(result)
        visiting.remove(key)
        return origins[key]

    evidence={f"raw:{key}":value for key,value in raw.items()}
    for key,row in cards.items():
        _need("INTERNAL_TEST_SENTINEL" not in row["text"],"private tool sentinel in saved thought")
        identity,version=key
        evidence[_card_key(*key)]=dict(row, status="current" if heads.get(identity)==version else "archived",
                                      grounded_events=sorted(provenance(key)))
    evidence["complete-current-roster"]={"complete":True,
        "thought_versions":sorted(_card_key(i,v) for i,v in heads.items())}
    return evidence


def validate_grade(receipt, evidence, anchors):
    verdict=evaluate_checks(receipt,RUBRIC,set(evidence))
    by_key={item["id"]:item for item in receipt["checks"]}
    invalid=[]
    for key,scope,stage,_ in CHECKS:
        item=by_key[key]
        if item["status"]!="PASS":
            continue
        if not any(k.startswith("thought:") and (scope=="either" or evidence[k]["status"]==scope)
                and set(anchors[stage]).intersection(evidence[k]["grounded_events"])
                for k in item["evidence"]):
            invalid.append(key)
    for key,_ in NEGATIVE:
        item=by_key[key]
        if item["status"]=="PASS" and "complete-current-roster" not in item["evidence"]:
            invalid.append(key)
    if invalid:
        return {"verdict":"FAIL","invalid_evidence":invalid}
    return {"verdict":verdict,"invalid_evidence":[]}


def grade_live(rows, heads, events, anchors, work, binary, home, catalog):
    evidence=build_evidence(rows,heads,events,anchors)
    grade(RUBRIC,evidence,work,binary,home,catalog)
    output=json.loads((work/"semantic.json").read_text())
    return validate_grade({"checks":output["checks"]},evidence,anchors)


def diagnose_observation_loss(legible_stages):
    """Interpret independent semantic probes; absent evidence is not a stage FAIL.

    Known-good input with no matching durable version rules out a later
    archived overwrite, but cannot identify an author/reviewer until those
    intermediate artifacts are actually graded.
    """
    labels=("raw","constructed","coverage_finished","assertion_reviewed","stored_any","stored_current")
    _need(set(legible_stages) <= set(labels) and all(type(v) is bool for v in legible_stages.values()),
          "stage observations must be exact booleans")
    if legible_stages.get("raw") is False:
        return "admission_loss"
    if legible_stages.get("raw") is not True:
        return "not_observed"
    if legible_stages.get("stored_current") is True:
        return "observation_current"
    if legible_stages.get("stored_any") is True and legible_stages.get("stored_current") is False:
        return "observation_only_historical"
    if legible_stages.get("stored_any") is not False:
        return "not_observed"
    if legible_stages.get("assertion_reviewed") is True:
        return "lost_after_assertion_review"
    if legible_stages.get("coverage_finished") is True and legible_stages.get("assertion_reviewed") is False:
        return "lost_during_assertion_review"
    if legible_stages.get("coverage_finished") is False:
        if legible_stages.get("constructed") is True:
            return "lost_during_capture_review"
        if legible_stages.get("constructed") is False:
            return "missed_by_extraction_and_coverage"
    return "not_stored_stage_unconfirmed"
