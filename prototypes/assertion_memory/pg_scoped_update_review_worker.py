"""Worker for the explicitly admitted isolated TEST scoped UPDATE profile."""
from dataclasses import dataclass
import re

from .pg_current_update_worker import run_checked_update
from .pg_stock_intake_review import _sql


@dataclass(frozen=True, eq=False)
class ScopedUpdateReviewWorker:
    schema: str
    capture_connect: object
    scoped_connect: object
    session: str
    scope: str
    profile_digest: str
    model: object
    main: object
    checker: object

    def __post_init__(self):
        if (not re.fullmatch('[a-z_][a-z_0-9]{0,57}_test',self.schema)
                or not self.session or not self.scope
                or not re.fullmatch('[a-f0-9]{64}',self.profile_digest)):
            raise ValueError('expected an explicit scoped UPDATE binding')

    def _dispatch(self,operation,batch=None,receipt=None,token=None,prior=None,card=None,proofs=None):
        row=_sql(self.scoped_connect,
            f'SELECT {self.schema}.dispatch_scoped_update(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)',
            (operation,self.profile_digest,self.session,self.scope,batch,receipt,token,prior,card,proofs))
        return row[0] if row else None

    def step(self,is_pausing):
        if is_pausing():
            return False
        candidate=self._dispatch('next')
        if candidate is None or is_pausing():
            return False
        batch,receipt=candidate['batch_id'],candidate['receipt_sha256']

        def claim():
            value=self._dispatch('claim',batch,receipt)
            if value is None:
                return None
            return value['event'],value['prior'],value['token']

        def publish(token,prior,card,proofs):
            return self._dispatch('publish',batch,receipt,token,prior,card,proofs) in ('committed','already_committed')

        def refresh(token,prior):
            value=self._dispatch('refresh',batch,receipt,token,prior)
            if value is None:
                return None
            return value['event'],value['prior']

        return run_checked_update(claim,publish,refresh,self.model,self.main,self.checker)=='committed'
