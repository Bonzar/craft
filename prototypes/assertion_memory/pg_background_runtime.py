"""Resident workers for independently checked, scoped PostgreSQL jobs."""
import asyncio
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

    def step(self, role, routine, execute):
        connect = self.connections[role]
        rows = _sql(connect,f'SELECT * FROM {self.schema}.{routine}(%s,%s)',self.scope,True)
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
