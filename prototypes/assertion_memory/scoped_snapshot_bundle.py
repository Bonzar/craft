"""One canonical read snapshot for scope seed, job admission and permitted sidecars."""
from dataclasses import asdict, dataclass
import json

from .scoped_batch_seed import seed_scope, UnsafeProjection
from .scoped_sqlite_materializer import snapshot_material
from .scoped_advancing_material import job_slice, AdvancingMaterial


@dataclass(frozen=True)
class SourceView:
    event_id: str
    material: object
    jobs: tuple


@dataclass(frozen=True)
class Bundle:
    seed: object
    views: tuple


def read_bundle(canonical, events, *, max_bundle_bytes=16_000_000, **seed_options):
    if type(max_bundle_bytes) is not int or max_bundle_bytes < 1:
        raise ValueError("snapshot material budget must be positive")
    left, views = max_bundle_bytes, []

    def collect(db, event, selection, raw, versions):
        nonlocal left
        if not db.in_transaction:
            raise UnsafeProjection("material must use the scope seed read snapshot")
        if left <= 0:
            raise UnsafeProjection("scoped snapshot bundle budget exhausted")
        material = snapshot_material(db, selection, raw, versions, max_bytes=left)
        jobs = job_slice(db,material)
        left -= len(json.dumps((asdict(material),jobs),ensure_ascii=False).encode())
        if left < 0:
            raise UnsafeProjection("scoped snapshot bundle budget exhausted")
        views.append(SourceView(event.id,material,jobs))

    seed = seed_scope(canonical, events, collect_slice=collect, **seed_options)
    if tuple(view.event_id for view in views) != tuple(event.id for event in events):
        raise UnsafeProjection("material order differs from native source seed")
    return Bundle(seed,tuple(views))


class ScopedWindow:
    """Projection adapter for explicit isolated factory wiring only."""
    def __init__(self, engine, bundle):
        self.engine = engine
        self.bundle = bundle
        self.materializer = AdvancingMaterial(engine.thoughts)
        self.index = 0

    def open_source(self,event,raw,versions):
        if self.index >= len(self.bundle.views):
            raise UnsafeProjection("unexpected extra event in projection")
        view = self.bundle.views[self.index]
        if (view.event_id != event.id
                or {r[1] for r in view.material.raws} != {r["id"] for r in raw}
                or view.material.versions != tuple(versions)):
            raise UnsafeProjection("projection source input differs from canonical bundle")
        self.materializer.open(view.material,view.jobs,self.bundle.seed.physical_heads)
        self.index += 1
