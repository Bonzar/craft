"""Derive the private transport allowlist from verified employee cards.

No saved role mapping or employee names. The caller reads both the complete
Craft collection and the admitted chat bindings from trusted, separate sources.
This module never contacts a chat, starts a worker, or grants access.
"""
import json
from pathlib import Path
import re
import sys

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


if __name__ == "__main__":
    json.dump(directory(**json.load(sys.stdin)), sys.stdout, sort_keys=True)
