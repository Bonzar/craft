"""Pure projection. Never calls Craft, reads remote tasks or accepts task text."""
from uuid import UUID

NAMES = {"manifest": "Проверить манифест", "followup": "Сверить расхождения"}
FIELDS = ("Title", "slug", "dedupe", "state", "deps", "review_id")
SCHEMA = ('collections create --name "System operations TEST" --title Title '
          '--slug text --dedupe text --state text --deps text --review_id text '
          '--document {} --position end')


def create_plan(document, *, private, dedicated, existing, uncertain):
    if (private is not True or dedicated is not True or existing != []
            or uncertain is not False or str(UUID(document)) != document):
        raise ValueError("unverified target or previous outcome")
    return SCHEMA.format(document)


def rows(c, revision):
    prefix = "system-test-" + revision
    result = []
    for name, title in NAMES.items():
        if not any(e["job"] == name for e in c.events()):
            continue
        state = c.state(name)
        result.append(dict(zip(FIELDS, (
            title, name, prefix + "-" + name, state,
            prefix + "-manifest" if name == "followup" else "",
            revision if state == "done" else "",
        ))))
    return result
