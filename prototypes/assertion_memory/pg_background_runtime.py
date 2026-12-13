"""Resident workers for independently checked, scoped PostgreSQL jobs."""
import asyncio
from collections import deque
from contextlib import asynccontextmanager

from .pg_current_classification import consolidate_exact
from .pg_current_exact_query import run_exact_query
from .pg_stock_intake_review import _sql


class BackgroundScheduler:
    def __init__(self, connections, schema, session, scope, model, on_failure):
        self.connections = connections
        self.schema = schema
        self.scope = (session,scope)
        self.model = model
        self.on_failure = on_failure
        self.stop = asyncio.Event()

    def step(self, role, routine, execute, *, scope=None):
        connect = self.connections[role]
        rows = _sql(connect,f'SELECT * FROM {self.schema}.{routine}(%s,%s)',scope or self.scope,True)
        for (job,) in rows:
            if execute(connect,self.schema,job,self.model) == 'completed':
                return

    async def serve(self, role, routine, execute):
        try:
            while not self.stop.is_set():
                await asyncio.to_thread(self.step,role,routine,execute)
                try:
                    await asyncio.wait_for(self.stop.wait(),timeout=.2)
                except TimeoutError:
                    pass
        except Exception:
            self.on_failure()
            raise

    @asynccontextmanager
    async def lifespan(self, *, query_only=False):
        async with asyncio.TaskGroup() as group:
            group.create_task(self.serve('query','review_question_jobs',run_exact_query))
            if not query_only:
                group.create_task(self.serve('maintenance','review_consolidation_jobs',consolidate_exact))
            try:
                yield
            finally:
                self.stop.set()


class ScopedQueryScheduler(BackgroundScheduler):
    """One rotating dispatcher and a shared budget from the existing PG controls."""
    def __init__(self, connections, schema, scopes, model, on_failure):
        super().__init__(connections, schema, *scopes[0], model, on_failure)
        self.pending = deque(scopes)

    def controls(self):
        row = _sql(self.connections['owner'], f'SELECT * FROM {self.schema}.read_private_owner_parallelism()')
        if row is None:
            raise ValueError('current query scheduler authority unavailable')
        return row[0]

    def candidates(self, scopes, active, budget):
        sessions, scope_keys = zip(*scopes)
        return _sql(self.connections['query'], f"""
            SELECT q.id
            FROM unnest(%s::text[],%s::text[]) WITH ORDINALITY AS lane(session_id,scope,position)
            CROSS JOIN LATERAL {self.schema}.review_question_jobs(lane.session_id,lane.scope) q
            WHERE NOT (q.id=ANY(%s::text[]))
            ORDER BY lane.position, q.id
            LIMIT %s
        """, (list(sessions),list(scope_keys),list(active),budget), True)

    async def serve_scopes(self, group):
        active = {}
        while not self.stop.is_set():
            active = {job:task for job,task in active.items() if not task.done()}
            capacity = await asyncio.to_thread(self.controls)
            if self.stop.is_set():
                break
            budget = capacity - len(active)
            if budget > 0:
                # Use one database lookup per scan, with the SQL claim still
                # enforcing its managed capacity when a ready job starts.
                width = min(capacity, len(self.pending))
                scopes = [self.pending[i] for i in range(width)]
                self.pending.rotate(-width)
                jobs = await asyncio.to_thread(self.candidates,scopes,tuple(active),budget)
                for (job,) in jobs:
                    if self.stop.is_set():
                        break
                    active[job] = group.create_task(asyncio.to_thread(
                        run_exact_query, self.connections['query'], self.schema, job, self.model))
            try:
                await asyncio.wait_for(self.stop.wait(), timeout=.2)
            except TimeoutError:
                pass

    @asynccontextmanager
    async def lifespan(self):
        try:
            async with asyncio.TaskGroup() as group:
                group.create_task(self.serve_scopes(group))
                try:
                    yield
                finally:
                    self.stop.set()
        except Exception:
            self.on_failure()
            raise
