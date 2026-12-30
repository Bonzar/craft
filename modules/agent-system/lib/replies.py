"""Select a current reply from trusted, de-identified snapshots.

This is a read-only decision. The caller owns source identities, routing,
confirmation and the final re-read. No text, addresses or storage here.
"""

import json
import sys


def require(ok):
    if not ok:
        raise ValueError("inconsistent snapshot")


def fields(obj, *names):
    require(isinstance(obj, dict) and obj.keys() == set(names))
    return (obj[name] for name in names)


def number(value):
    require(type(value) is int and value > 0)
    return value


def index_requests(requests):
    """An intent may first be visible without a Craft block, then with one."""
    by_key, children, bindings = {}, {}, {}
    for item in requests:
        key, block, version, parent = fields(item, "key", "block", "version", "replaces")
        number(key)
        number(version)
        if block is not None:
            require(bindings.setdefault(number(block), key) == key)
        if parent is not None:
            require(children.setdefault(number(parent), key) == key)
        prior = by_key.get(key)
        if prior:
            require((prior["version"], prior["replaces"]) == (version, parent))
            if block is None:
                continue
            require(prior["block"] in (None, block))
        by_key[key] = item
    require(children.keys() <= by_key.keys())
    return by_key, children, bindings


def index_rows(rows):
    by_block, links = {}, {}
    for row in rows:
        block, version, answers = fields(row, "block", "version", "answers")
        number(block)
        number(version)
        require(isinstance(answers, list))
        require(by_block.setdefault(block, row) == row)
        for reply in answers:
            answer, based_on = fields(reply, "answer", "version")
            number(based_on)
            require(links.setdefault(number(answer), block) == block)
    return by_block, links


def select(chain, rows, history, *, lookup_only):
    current = chain[-1]
    key = current["key"]
    seen = [history[q["key"]] for q in chain if q["key"] in history]
    visible = [item for item in seen if item["state"] == "shown"]
    review = {"key": key, "action": "review"}
    if any(item["state"] == "unknown" for item in seen) or len(visible) > 1:
        return review

    row = rows.get(current["block"])
    answer = None
    if row and row["version"] == current["version"] and len(row["answers"]) == 1:
        reply = row["answers"][0]
        if reply["version"] == current["version"]:
            answer = reply["answer"]

    if key in history:
        # A missing, overwritten or unconfirmed visible reply needs a person.
        if visible and visible[0]["key"] == key and visible[0]["answer"] == answer:
            return {"key": key, "action": "done"}
        return review
    if visible:
        previous = visible[0]["answer"]
        if answer is None:
            return {"key": key, "action": "withdraw", "previous": previous}
        return {"key": key, "action": "replace", "previous": previous, "answer": answer}
    if answer is not None:
        return {"key": key, "action": "matched" if lookup_only else "reply", "answer": answer}
    if current["block"] is None or (row and not row["answers"] and
                                    row["version"] == current["version"]):
        return {"key": key, "action": "wait"}
    return review


def validate(snapshot, owners):
    """Across reads an answer version belongs to exactly one question."""
    complete, requests, rows, history = fields(snapshot, "complete", "requests", "rows", "history")
    require(complete is True and isinstance(requests, list) and isinstance(rows, list))
    require(history is None or isinstance(history, list))
    by_key, children, bindings = index_requests(requests)
    by_block, links = index_rows(rows)
    # An unbound Craft row can be a correction whose write was interrupted.
    # Resolve its identity before using an older answer.
    require(by_block.keys() <= bindings.keys())
    for answer, block in links.items():
        require(owners.setdefault(answer, bindings[block]) == bindings[block])
    seen = {}
    for item in history or ():
        key, answer, state = fields(item, "key", "answer", "state")
        require(number(key) in by_key and state in ("shown", "withdrawn", "unknown"))
        require(owners.setdefault(number(answer), key) == key)
        require(seen.setdefault(key, item) == item)
    return by_key, children, by_block, seen


def resolve(by_key, children, by_block, seen, *, lookup_only, held=None):
    """One result per chain. Recovery can confirm facts but never suggest a send."""
    results = []
    count = 0
    for item in by_key.values():
        if item["replaces"] is not None:
            continue
        chain = [item]
        # Each child has a single parent. Cycles have no root.
        while chain[-1]["key"] in children:
            chain.append(by_key[children[chain[-1]["key"]]])
        count += len(chain)
        result = select(chain, by_block, seen, lookup_only=lookup_only)
        if held is not None and (any(q["key"] in held for q in chain)
                                 or result["action"] not in ("matched", "done", "wait", "review")):
            result = {"key": chain[-1]["key"], "action": "review"}
        results.append(result)
    require(count == len(by_key))
    return sorted(results, key=lambda item: item["key"])


def plan(snapshot):
    return resolve(*validate(snapshot, {}), lookup_only=snapshot["history"] is None)


def recover(pair):
    """Retain interrupted intents, never stale answers or assumed display facts."""
    before, current = fields(pair, "before", "current")
    owners = {}
    prior, _, prior_rows, old = validate(before, owners)
    latest, _, rows, seen = validate(current, owners)
    by_key, children, _ = index_requests(before["requests"] + current["requests"])
    held = {key for key, item in prior.items()
            if item["block"] is not None and latest.get(key, {}).get("block") is None}
    # A correction needs its own signed answer. Reassigning the old answer's
    # version during recovery cannot establish a match, even after display.
    for block, row in rows.items():
        if block not in prior_rows or len(row["answers"]) != 1:
            continue
        reply = row["answers"][0]
        key = owners[reply["answer"]]
        if key not in children and any(
                prev["answer"] == reply["answer"] and prev["version"] != reply["version"]
                for prev in prior_rows[block]["answers"]):
            held.add(key)
    for key, previous in old.items():
        now = seen.get(key)
        if previous == now:
            continue
        if (previous["state"] == "unknown" and now and now["state"] == "shown"
                and previous["answer"] == now["answer"]):
            continue
        held.add(key)
    return resolve(by_key, children, rows, seen, lookup_only=True, held=held)


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs))
    return obj


if __name__ == "__main__":
    try:
        require(sys.argv[1:] in ([], ["--recover"]))
        reader = recover if sys.argv[1:] else plan
        result = reader(json.load(sys.stdin, object_pairs_hook=unique))
    except (ValueError, RecursionError, OSError):
        print('{"action":"review"}')
        sys.exit(2)
    print(json.dumps(result, separators=(",", ":")))
