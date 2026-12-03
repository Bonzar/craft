"""Loading consecutive source-time slices into one isolated SQLite projection."""
from .scoped_batch_seed import UnsafeProjection


def job_slice(db, material, *, max_jobs=1024):
    """Copy only read-policy fields, never lease, errors, hidden output or checkpoints."""
    if type(max_jobs) is not int or max_jobs < 1 or len(material.raws) > max_jobs:
        raise UnsafeProjection("capture job slice exceeds bound")
    jobs = []
    for raw in material.raws:
        rows = db.execute(
            "SELECT id,event_id,status,phase,updated_at,available_at FROM memory_capture_jobs "
            "WHERE event_id=? AND phase!='excluded' LIMIT 2", (raw[1],)).fetchall()
        if len(rows) != 1:
            raise UnsafeProjection("admitted raw lacks one exact capture job")
        jobs.append(tuple(rows[0]))
    return tuple(jobs)


def _add_or_match(db, table, columns, keys, records):
    """Only additive or bit-for-bit immutable rows, never silent overwrites."""
    for record in records:
        key = tuple(record[columns.index(column)] for column in keys)
        old = db.execute("SELECT " + ",".join(columns) + " FROM " + table + " WHERE "
                         + " AND ".join(column+"=?" for column in keys), key).fetchone()
        if old is None:
            db.execute("INSERT INTO " + table + "(" + ",".join(columns) + ") VALUES ("
                       + ",".join("?" for _ in columns) + ")",record)
        elif tuple(old) != tuple(record):
            raise UnsafeProjection("overlapping scoped slice changed immutable material")


class AdvancingMaterial:
    """Owns only scoped immutable baseline and explicit exact projected writes.

    Normal ThoughtSelection is still required on the isolated engine for each
    cutoff. The loader does not broaden timestamp admission or lease jobs.
    """
    def __init__(self, thoughts):
        self.thoughts = thoughts
        self.baseline = {}
        self.open_raw_ids = set()

    def open(self, material, jobs, physical_heads):
        from .scoped_sqlite_materializer import _RAW

        identities = {row[1] for row in material.raws}
        if ({row[1] for row in jobs} != identities or len(jobs) != len(identities)
                or not self.open_raw_ids <= identities):
            raise UnsafeProjection("projected source windows are not one ordered admitted cohort")
        known = {head.id: head.version for head in physical_heads}
        roots = dict(material.roots)
        if any(known.get(key) != version for key,version in roots.items()):
            raise UnsafeProjection("hidden physical head cannot be materialized")
        next_baseline = dict(self.baseline)
        with self.thoughts.store.transaction(write=True) as db:
            _add_or_match(db,"memory_raw_events",("rowid",*_RAW),("id",),material.raws)
            _add_or_match(db,"memory_event_positions",("event_id","position"),("event_id",),material.positions)
            _add_or_match(db,"memory_capture_jobs",
                          ("id","event_id","status","phase","updated_at","available_at"),("id",),jobs)
            for version in material.versions:
                key, number = version.id, version.version
                existing = self.thoughts.get(key,number)
                if existing is not None:
                    if existing != version:
                        raise UnsafeProjection("canonical version collides with projected publication")
                    continue
                if key in roots and key not in self.baseline and self.thoughts.get(key) is not None:
                    raise UnsafeProjection("new canonical head collides with previous projected insert")
                activate = roots.get(key) == number and key not in self.baseline
                self.thoughts._insert(db,version,activate=activate)
            for key, number in roots.items():
                if key in self.baseline and self.baseline[key] != number:
                    raise UnsafeProjection("physical baseline changed between scoped slices")
                actual = self.thoughts.get(key)
                if actual is None or actual.id != key or actual.version < number:
                    raise UnsafeProjection("projection lost its exact head or previously published successor")
                next_baseline[key] = number
            _add_or_match(db,"memory_thought_links",
                          ("id","source_id","source_version","target_id","target_version","payload"),
                          ("id",),material.links)
            _add_or_match(db,"memory_thought_reuse_checks",
                          ("thought_id","version","question","frontier","proofs"),
                          ("thought_id","version","question"),material.question_proofs)
        self.baseline, self.open_raw_ids = next_baseline, identities
