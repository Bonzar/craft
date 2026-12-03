"""Experimental ordered planner for a bounded, fictional, isolated Base run.

No serving data is accepted. This proof copies the tiny synthetic DB in
memory; a deployable adapter must bound or project only the required scope.
"""
import ast
from contextlib import contextmanager
from copy import copy
from dataclasses import replace
import inspect
from pathlib import Path
import textwrap

from atomic_batch_reservations import Reservation, identity_and_clock, publication_slot


class ReplayPlan:
    def __init__(self, plan, slot, expected):
        self.plan, self.slot, self.expected = plan, slot, expected

    def __getattr__(self, key):
        return getattr(self.plan, key)

    def commit(self):
        from prototypes.assertion_memory.thought_store import ThoughtConflict
        with publication_slot(self.slot):
            observed = self.plan.commit()
        if observed != self.expected:
            raise ThoughtConflict('atomic replay differs from the verified projection')
        return observed


def _for_publication(plan, live_engine):
    """Rebind the reviewed pre-write snapshot without sharing mutable heads."""
    research = copy(plan.research)
    selection = copy(research.selection)
    # ThoughtSelection.publish advances these structures even when the
    # underlying store is only the isolated projection.
    for name in ("_selected", "_observed_heads", "_nodes"):
        setattr(selection, name, getattr(selection, name).copy())
    selection.thoughts, selection.store = live_engine.thoughts, live_engine.store
    selected_engine = copy(research.engine)
    selected_engine.thoughts, selected_engine.store = selection, live_engine.store
    research.selection, research.engine = selection, selected_engine
    return replace(plan, research=research)


@contextmanager
def _project_engine(engine, events):
    from prototypes.assertion_memory.storage import MemoryStore
    from prototypes.assertion_memory.thought_store import ThoughtStore
    from prototypes.assertion_memory.thought_engine import ThoughtEngine

    store = engine.store
    path = Path(store.path).resolve(strict=True)
    if (path.name != 'synthetic-batches.sqlite3' or not path.is_relative_to(Path('/dev/shm'))
            or store._writing or store._connection.in_transaction
            or not events or any(not str(e.session_id).startswith('autocapture-fictional-') for e in events)):
        raise ValueError('ordered trial accepts only fictional replay under /dev/shm')
    # Take only a bounded in-memory copy of this fictional data and release
    # the source read transaction before any model work.
    with MemoryStore(':memory:') as copy:
        with store.transaction() as conn:
            if conn.execute('PRAGMA page_count').fetchone()[0] * conn.execute('PRAGMA page_size').fetchone()[0] > 16_000_000:
                raise ValueError('synthetic trial snapshot exceeds its memory budget')
            conn.backup(copy._connection)
        yield ThoughtEngine(ThoughtStore(copy), engine.model, engine.candidates,
                            gateway=engine.gateway, retrieval=engine.retrieval)


def ordered_assertions(worker, admitted, prepared, check):
    from prototypes.assertion_memory.capture_question_research import prepare_assertion
    from prototypes.assertion_memory.thought_processing_selection import canonical_session_id, processing_cohort
    from prototypes.assertion_memory.diagnostic_privacy import diagnostic_scope
    if not admitted:
        return {}
    plans = {}
    with _project_engine(worker.engine, admitted) as planning:
        for event in admitted:
            accepted = []
            with processing_cohort((canonical_session_id(event),)), diagnostic_scope():
                for pair in prepared[event.id][2]:
                    check()
                    plan = prepare_assertion(planning, event, pair, lambda: worker.capture_cycle(event.id),
                                             context_limit=worker.context_limit)
                    replay = _for_publication(plan, worker.engine)
                    slot = Reservation.new()
                    with publication_slot(slot):
                        expected = plan.commit()
                    accepted.append(ReplayPlan(replay, slot, expected))
            plans[event.id] = accepted
    return plans


def _change(old, substitutions, injected):
    source = textwrap.dedent(inspect.getsource(old))
    for before, after in substitutions:
        if source.count(before) != 1:
            raise ValueError(f'not an exact match for {old.__qualname__}')
        source = source.replace(before, after)
    env = dict(old.__globals__, **injected)
    exec(compile(ast.parse(source), old.__code__.co_filename, 'exec'), env)
    return env[old.__name__]


def install():
    from prototypes.assertion_memory.thought_processing import TracedThoughtWorker
    from prototypes.assertion_memory.thought_store import ThoughtStore

    original = ThoughtStore.publish
    assign = "    thought_id = _text(thought_id, 'thought_id') if thought_id is not None else 'thought-' + uuid.uuid4().hex"
    updates = [
        (assign, """    reservation = _trial_identity(thought_id)
    if reservation is None:
    """ + assign + """
        created_at = None
    else:
        thought_id, created_at, empty_version = reservation
        if empty_version is not None:
            expected_version = empty_version"""),
        ('created_at=datetime.now(timezone.utc).isoformat(), **material',
         'created_at=created_at or datetime.now(timezone.utc).isoformat(), **material'),
    ]
    patched_publish = _change(original, updates, {'_trial_identity': identity_and_clock})

    old = TracedThoughtWorker._publish_source_window
    before = ("                with processing_cohort((canonical_session_id(event),)):\n"
              "                    plans[event.id] = self._prepare_source_assertions(event, bound[event.id])\n"
              "        self._capture_assertion_plans = plans")
    after = ("        plans = _trial_ordered(self, admitted, prepared, check)\n"
             "        self._capture_assertion_plans = plans")
    patched_worker = _change(old, [(before, after)], {'_trial_ordered': ordered_assertions})
    ThoughtStore.publish = patched_publish
    TracedThoughtWorker._publish_source_window = patched_worker
