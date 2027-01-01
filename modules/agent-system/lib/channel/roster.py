"""Derive the private transport allowlist from verified employee cards.

No saved role mapping or employee names. The caller reads both the complete
Craft collection and the admitted chat bindings from trusted, separate sources.
This module never contacts a chat, starts a worker, or grants access.
"""
import hashlib
import io
import json
from pathlib import Path
import re
import sys
import zipfile

if __name__ == "__main__" and sys.flags.isolated:
    # -I omits the script directory. Load the checked-out sibling, never cwd.
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from delivery import IDENT, craft_id, identifier, validate


LINK = re.compile(r"\[Написать в рабочий чат\]\(https://chatgpt\.com/local/("
                  + IDENT.pattern + r")\)")


def directory(locations, people, bindings, intake_head, *, complete, hr_contact=None):
    """An employee can change roles. Only a single verified address can route work."""
    if complete is not True or not people or not bindings:
        raise ValueError("incomplete directory")
    if {"channels", "intake", "roles", "hr"} & locations.keys():
        raise ValueError("derive destinations from the directory")
    roster, addresses, linked = {}, {}, set()
    for card in people:
        employee = craft_id(card["id"])
        if employee in roster or card.get("type") != "collectionItem":
            raise ValueError("ambiguous employee record")
        roster[employee] = card
        for line in card.get("content", []):
            match = LINK.fullmatch(line.get("markdown", ""))
            if match:
                channel = match[1]
                if channel in addresses or employee in linked:
                    raise ValueError("ambiguous channel")
                addresses[channel] = employee
                linked.add(employee)

    admitted = {}
    for binding in bindings:
        employee, channel = craft_id(binding["employee"]), identifier(binding["channel"])
        if (employee in admitted or addresses.get(channel) != employee or
                binding.get("admitted") is not True):
            raise ValueError("unconfirmed or mismatched employee binding")
        props = roster[employee]["properties"]
        if props.get("state") == "Работает" and props.get("availability") == "Принимает задачи":
            admitted[employee] = channel

    head = craft_id(intake_head)
    if head not in admitted:
        raise ValueError("no available intake owner")
    result = {**locations, "channels": sorted(admitted.values()), "intake": admitted[head]}
    if "staff" in locations or hr_contact is not None:
        if craft_id(hr_contact) not in admitted:
            raise ValueError("no available personnel desk")
        result["hr"] = admitted[hr_contact]
    return validate(result)


def onboard(active, joining, snapshot):
    """Only add the independently admitted chat of this one employee."""
    validate(active)
    employee = craft_id(joining)
    candidate = directory(**snapshot)
    matches = [b["channel"] for b in snapshot["bindings"] if b["employee"] == employee]
    if len(matches) != 1 or matches[0] in active["channels"]:
        raise ValueError("expected a new approved employee contact")
    # Rebuilding from a partial approval list can silently drop a colleague.
    # An intake transfer, departure or unrelated edit needs separate review.
    expected = {**active, "channels": sorted([*active["channels"], matches[0]])}
    if expected != candidate:
        raise ValueError("expected only the new employee to join")
    return candidate


def active_directory(path, base):
    # Read the reviewed directory as data. Never execute the previous client.
    data = Path(path).read_bytes()
    if hashlib.sha256(data).hexdigest() != base:
        raise ValueError("previous package mismatch")
    with zipfile.ZipFile(io.BytesIO(data)) as client:
        if client.namelist().count("directory.json") != 1:
            raise ValueError("ambiguous previous directory")
        return validate(json.loads(client.read("directory.json")))


def main(args):
    if args and (len(args) != 3 or args[0] != "--join"):
        sys.exit("Use roster.py [--join CURRENT_PACKAGE CURRENT_SHA256] < SNAPSHOT")
    try:
        snapshot = json.load(sys.stdin)
        if args:
            active = active_directory(args[1], args[2])
            result = onboard(active, snapshot.pop("joining"), snapshot)
        else:
            result = directory(**snapshot)
    except (KeyError, TypeError, AttributeError, ValueError, OSError, zipfile.BadZipFile):
        sys.exit("Check the complete snapshot, employee admission and current package")
    json.dump(result, sys.stdout, sort_keys=True)


if __name__ == "__main__":
    main(sys.argv[1:])
