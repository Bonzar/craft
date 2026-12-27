"""Offline concurrency regression for a shared persistent team plan."""
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import Manager
from tempfile import TemporaryDirectory
import unittest

from test_teams import Storage, Teams, spec


def open_plan(directory, session, count):
    plan = {'root': spec(None, 'lead', 'coordinator')}
    for n in range(10):
        plan[f'm{n}'] = spec('root', f'lead{n}', 'coordinator', False)
    for n in range(count - len(plan)):
        plan[f'w{n}'] = spec(f'm{n%10}', f'worker{n}')
    return Teams(Storage(directory, session), 'race', plan, {'test'})


def compete(directory, session, count, index, ready):
    team = open_plan(directory, session, count)
    owner = f'worker{index}'
    ready.wait(timeout=15)
    try:
        return team.reserve(f'w{index}', owner, {owner:'idle'}, 60)
    except ValueError:
        if team.snapshot()['nodes'][f'w{index}']['state'] != 'running':
            raise
        return None


class ConcurrentRecovery(unittest.TestCase):
    def test_single_owner_after_process_exit(self):
        for count in (100, 500):
            with self.subTest(count=count), TemporaryDirectory() as directory:
                team = open_plan(directory, 'first', count)
                team.accept('root', 'lead')
                for i in range(2):
                    for key, manager, owner in [(f'm{i}', 'lead', f'lead{i}'),
                                                (f'w{i}', f'lead{i}', f'worker{i}')]:
                        team.offer(key, manager, {owner:'idle'})
                        team.accept(key, owner)
                with Manager() as manager, ProcessPoolExecutor(max_workers=4) as pool:
                    ready = manager.Barrier(4)
                    jobs = [pool.submit(compete, directory, f'process{i}', count, i%2, ready)
                            for i in range(8)]
                    results = [job.result(timeout=30) for job in jobs]
                recovered = open_plan(directory, 'recovered', count)
                state = recovered.snapshot()
                self.assertEqual(len(state['nodes']), count)
                self.assertEqual(set(state['claims']), {'w0','w1'})
                for i in range(2):
                    key, owner = f'w{i}', f'worker{i}'
                    claim = state['claims'][key]
                    self.assertEqual([x for x in results[i::2] if x], [claim['token']])
                    self.assertEqual(state['nodes'][key]['attempt'], 1)
                    recovered.bind(key, claim['token'], owner, key)
                    event = dict(threadId=owner, turn=dict(id=key, status='completed'))
                    artifact = str(i)*64
                    self.assertTrue(recovered.completed(event, artifact))
                    recovered.review(key, 'qa', artifact, True)
                    self.assertFalse(recovered.completed(event, artifact))
                final = open_plan(directory, 'last', count).snapshot()
                self.assertFalse(final['claims'])
                self.assertEqual(set(final['receipts']), {'w0','w1'})
