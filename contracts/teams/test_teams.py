from pathlib import Path
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor

from jarvis.storage import Storage
from teams import Teams


def spec(parent, owner, role='worker', join=True, deps=()):
    return dict(parent=parent, owner=owner, ownerRole=role, join=join,
                needs=list(deps), rights=['test'], scope='system.fixture',
                done='checks.pass', reviewer='qa')


PLAN = {'root': spec(None, 'lead', 'coordinator'),
        'branch': spec('root', 'mgr', 'coordinator', False),
        'a': spec('branch', 'alice'), 'b': spec('branch', 'bob'),
        'temp': spec('branch', 'ops', 'coordinator'),
        'c': spec('temp', 'carol'), 'd': spec('branch', 'dan', deps=['a'])}
ART = 'a' * 64


class Contract(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now = 100
        self.open('parent')
        for key, s in PLAN.items():
            if s['parent']:
                manager = PLAN[s['parent']]['owner']
                self.t.offer(key, manager, {s['owner']: 'idle'})
            self.t.accept(key, s['owner'])

    def open(self, session):
        self.t = Teams(Storage(self.tmp.name, session), 'project', PLAN,
                       {'test'}, clock=lambda: self.now)

    def start(self, key):
        owner = PLAN[key]['owner']
        token = self.t.reserve(key, owner, {owner: 'idle'}, 10)
        self.t.bind(key, token, owner, key)
        return dict(threadId=owner, turn=dict(id=key, status='completed'))

    def finish(self, key, params=None):
        params = params or self.start(key)
        self.t.completed(params, ART)
        self.t.review(key, 'qa', ART, True)

    def test_survival(self):
        self.finish('root')
        del self.t
        self.open('successor')
        with ThreadPoolExecutor(3) as pool:
            a, b, c = pool.map(self.start, 'abc')
        self.assertEqual(len(self.t.snapshot()['claims']), 3)
        self.assertRaises(ValueError, self.start, 'd')
        self.finish('a', a)
        before = self.t.snapshot()
        self.assertFalse(self.t.completed(a, ART))
        self.assertEqual(before, self.t.snapshot())
        self.finish('c', c)
        self.finish('temp')
        self.assertRaises(ValueError, self.start, 'branch')
        self.finish('b', b)
        self.finish('d')
        self.finish('branch')
        self.open('audit')
        state = self.t.snapshot()
        self.assertFalse(state['claims'])
        self.assertTrue(all(n['state'] == 'closed' for n in state['nodes'].values()))
        self.assertEqual(len(state['receipts']), len(PLAN))

    def test_stop_waits_for_native_terminal(self):
        params = self.start('a')
        pending = self.t.cancel('branch')
        self.assertEqual(len(pending), 1)
        self.now += 20
        self.t.recover('a', pending[0]['token'], 'unknown')
        self.assertIn('a', self.t.snapshot()['claims'])
        params['turn']['status'] = 'interrupted'
        self.t.completed(params)
        self.assertFalse(self.t.cancel('branch'))
        self.assertFalse(self.t.snapshot()['claims'])
        self.assertEqual(self.t.snapshot()['nodes']['a']['state'], 'cancelled')

    def test_fencing(self):
        old = self.t.reserve('a', 'alice', {'alice': 'provisionable'}, 1)
        self.now += 2
        self.t.recover('a', old, 'never_started')
        new = self.t.reserve('a', 'alice', {'alice': 'idle'}, 5)
        self.assertNotEqual(old, new)
        self.assertRaises(ValueError, self.t.bind, 'a', old, 'alice', 'old')
        self.t.bind('a', new, 'alice', 'new')
        self.now += 6
        self.t.recover('a', new, 'active')
        self.assertEqual(self.t.snapshot()['claims']['a']['until'], 168)

    def test_review_and_conflict(self):
        self.assertIsNone(self.t.reserve('a', 'alice', {'alice': 'busy'}, 5))
        self.assertEqual(self.t.snapshot()['events'][-1], ['conflict', 'a', 'branch'])
        params = self.start('a')
        self.t.completed(params, ART)
        self.assertRaises(ValueError, self.t.completed, params, 'b' * 64)
        self.assertRaises(ValueError, self.t.review, 'a', 'alice', ART, True)
        self.t.review('a', 'qa', ART, False)
        self.assertRaises(ValueError, self.t.resolve, 'a', 'lead')
        self.t.resolve('a', 'mgr')
        self.assertEqual(self.t.snapshot()['nodes']['a']['state'], 'accepted')

    def test_policy(self):
        for changes in [dict(needs=['d']), dict(parent='a'), dict(rights=['write']),
                        dict(scope='Today'), dict(reviewer='alice'), dict(join=False)]:
            plan = dict(PLAN, a=dict(PLAN['a'], **changes))
            self.assertRaises(ValueError, Teams, self.t.store, 'other', plan, {'test'})

    def test_competing_supervisors(self):
        def claim(_):
            try:
                return self.t.reserve('a', 'alice', {'alice': 'idle'}, 1)
            except ValueError:
                return None
        with ThreadPoolExecutor(8) as pool:
            self.assertEqual(sum(bool(x) for x in pool.map(claim, range(8))), 1)

    def test_creator_process_exits(self):
        import subprocess
        import sys
        subprocess.run([sys.executable, '-c', """
import sys
sys.path.insert(0, sys.argv[2])
from test_teams import *
import sys
t = Teams(Storage(sys.argv[1], 'creator'), 'separate', PLAN, {'test'})
t.accept('root', 'lead')
t.offer('branch', 'lead', {'mgr': 'idle'})
t.accept('branch', 'mgr')
""", self.tmp.name, str(Path(__file__).resolve().parent)], check=True)
        t = Teams(Storage(self.tmp.name, 'next'), 'separate', PLAN, {'test'})
        self.assertIsNone(t.offer('a', 'mgr', {'alice': 'provisionable', 'free': 'idle'}))
        self.assertTrue(t.offer('a', 'mgr', {'alice': 'idle'}))
        t.accept('a', 'alice')
        self.assertTrue(t.reserve('a', 'alice', {'alice': 'idle'}, 10))
