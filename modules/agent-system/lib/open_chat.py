"""Package only a verified Craft section and its two queue addresses for ChatGPT."""

import io
import json
import os
from pathlib import Path
import re
import sys
import zipfile


TEMPLATE = Path(__file__).resolve().parents[1] / "chatgpt" / "SKILL.md.in"
ID = re.compile(r"[A-Fa-f0-9]{8}(?:-[A-Fa-f0-9]{4}){3}-[A-Fa-f0-9]{12}")


def require(ok):
    if not ok:
        raise ValueError("invalid routing source")


def one(parent, kind, title):
    children = parent.get("content")
    require(isinstance(children, list) and all(isinstance(x, dict) for x in children))
    matches = [x for x in children if x.get("markdown") == title]
    require(len(matches) == 1 and matches[0].get("type") == kind)
    return matches[0]


def bindings(root):
    require(isinstance(root, dict) and root.get("type") == "page"
            and not root.get("nextCursor")
            and isinstance(root.get("markdown"), str) and root["markdown"].endswith(" #проект"))
    section = one(root, "page", "Общение через Дота #раздел")
    inbox = one(root, "page", "Входящие #заметка")
    blocks = section.get("content")
    require(not section.get("nextCursor") and not inbox.get("nextCursor"))
    require(isinstance(blocks, list) and all(isinstance(x, dict) for x in blocks))
    addresses = {"rules": section.get("id")}
    for key, title in (("requests", "Обращения в компанию"), ("news", "Вопросы и новости")):
        target = one(inbox, "collection", title).get("id")
        pattern = re.compile(r"\[" + re.escape(title) + r"\]\(block://([^)]+)\)")
        links = [link for block in blocks if block.get("type") == "text"
                 for link in pattern.findall(str(block.get("markdown", "")))]
        require(links == [target])
        addresses[key] = target
    ids = [root.get("id"), inbox.get("id"), *addresses.values()]
    require(all(isinstance(v, str) and ID.fullmatch(v) for v in ids))
    require(len({v.lower() for v in ids}) == len(ids))
    return addresses


def build(root, approved):
    # A link and its target may have been replaced together in the same
    # document. Authority must come from a separately verified source.
    routes = bindings(root)
    require(approved == {"project": root["id"], **routes})
    body = TEMPLATE.read_text(encoding="utf-8")
    for key, value in routes.items():
        marker = "{{" + key + "}}"
        require(body.count(marker) == 1)
        body = body.replace(marker, value)
    require("{{" not in body and "}}" not in body)
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr(zipfile.ZipInfo("company-relay/SKILL.md"), body.encode())
    return data.getvalue()


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs))
    return obj


if __name__ == "__main__":
    try:
        require(len(sys.argv) == 2)
        data = json.load(sys.stdin, object_pairs_hook=unique)
        require(isinstance(data, dict) and data.keys() == {"root", "approved"})
        package = build(data["root"], data["approved"])
        fd = os.open(sys.argv[1], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as out:
            out.write(package)
    except (OSError, ValueError, RecursionError):
        sys.exit("Could not build the private skill. Check the source and use a new path.")
