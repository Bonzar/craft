"""Default-off scoped projection factory for explicitly configured synthetic replay."""
from contextlib import contextmanager
from pathlib import Path

from .scoped_batch_seed import UnsafeProjection
from .scoped_snapshot_bundle import read_bundle, ScopedWindow


def _require_synthetic(path):
    path = Path(path).resolve(strict=True)
    if path.name != "synthetic-batches.sqlite3" or not path.is_relative_to(Path("/dev/shm")):
        raise UnsafeProjection("isolated projection requires an admitted synthetic work database")


class IsolatedScopedFactory:
    def __init__(self, engine):
        _require_synthetic(engine.store.path)
        self.engine = engine
        self.bundle = None

    def seed(self, canonical, events, **options):
        if self.bundle is not None or canonical is not self.engine.thoughts:
            raise UnsafeProjection("projection factory cannot mix canonical seeds")
        if not events or any(not str(event.session_id).startswith("autocapture-fictional-") for event in events):
            raise UnsafeProjection("isolated projection accepts fictional autocapture only")
        self.bundle = read_bundle(canonical, events, **options)
        return self.bundle.seed

    @contextmanager
    def project(self):
        from .storage import MemoryStore
        from .queue import CaptureQueue
        from .thought_store import ThoughtStore
        from .thought_engine import ThoughtEngine
        bundle, self.bundle = self.bundle, None
        if bundle is None:
            raise UnsafeProjection("a scoped project requires its matching canonical snapshot")
        with MemoryStore(":memory:") as store:
            # Initialize real raw context/admission schema but never claim a job.
            CaptureQueue(store)
            projected = ThoughtEngine(ThoughtStore(store), self.engine.model,
                self.engine.candidates, retrieval=self.engine.retrieval)
            yield ScopedWindow(projected,bundle)


def configure_isolated_worker(worker):
    """Explicit per-worker opt-in; serving worker defaults and queues stay unchanged."""
    if getattr(worker,"scoped_projection_factory",None) is not None:
        raise UnsafeProjection("isolated worker already has a scoped factory")
    factory = IsolatedScopedFactory(worker.engine)
    worker.scoped_projection_factory = factory.project
    worker.scoped_seed_builder = factory.seed
    return factory


def install_isolated_native_worker():
    """Explicit test harness entrypoint; never call from application startup."""
    from functools import wraps
    from .thought_processing import TracedThoughtWorker
    original = TracedThoughtWorker.__init__
    if getattr(original,"_scoped_eval_opt_in",False):
        raise UnsafeProjection("isolated worker factory registered twice")
    @wraps(original)
    def opted_in(worker,*a,**kw):
        original(worker,*a,**kw)
        configure_isolated_worker(worker)
    opted_in._scoped_eval_opt_in=True
    TracedThoughtWorker.__init__=opted_in
