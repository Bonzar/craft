import unittest
from progress_drain import bind


def require(value, message):
    if not value:
        raise RuntimeError(message)


class PairReviewDrain(unittest.IsolatedAsyncioTestCase):
    async def test_pending_pairs_are_run_even_after_other_lanes_idle(self):
        dispatches = []
        def dispatch(*args):
            dispatches.append(args)
        def snapshot(*args):
            return ('completed','done',None), {'query':{},'maintenance':{},
                'pair_review':{'pending':1} if len(dispatches)==1 else {'completed':1}}
        result = await bind(snapshot, dispatch, require)(type('C',(),{'db':'synthetic'})(), '.', '.', 'one', 2)
        self.assertEqual(len(dispatches), 2)
        self.assertEqual(result['pair_review'], {'completed':1})

    async def test_pair_failure_is_not_pass(self):
        def snapshot(*args):
            return ('completed','done',None), {'query':{},'maintenance':{},'pair_review':{'failed':1}}
        with self.assertRaisesRegex(RuntimeError, 'pair_review work failed'):
            await bind(snapshot, lambda *args:None, require)(type('C',(),{'db':'synthetic'})(), '.', '.', 'one', 2)
