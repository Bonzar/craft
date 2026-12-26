"""Persistent handoff contract. Only a trusted supervisor calls this module."""
import json
import re
import time
from hashlib import sha256

from jarvis.storage import PERSISTENT
from jarvis.trace import Trace


def check(value):
    if not value:
        raise ValueError('invalid team transition or policy')


def label(value):
    check(isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_.-]{1,128}', value))
    return value


def digest(*args):
    return sha256(json.dumps(args, sort_keys=True).encode()).hexdigest()


def validate(plan, rights):
    check(set(rights) <= {'test', 'inspect', 'draft'})
    roots = [k for k, s in plan.items() if s['parent'] is None]
    check(len(roots) == 1)
    pending = {}
    for k, s in plan.items():
        label(k)
        check(set(s) == set('parent owner ownerRole join needs rights scope done reviewer'.split()))
        check(label(s['scope']).startswith('system.') and label(s['done']))
        check(label(s['owner']) != label(s['reviewer']))
        check(s['ownerRole'] in ('worker', 'coordinator') and type(s['join']) is bool)
        parent = s['parent']
        if parent is not None:
            check(parent in plan and plan[parent]['ownerRole'] == 'coordinator')
            check(s['join'] or s['ownerRole'] == 'coordinator')
            check(s['scope'] == plan[parent]['scope'])
        check(s['rights'] and set(s['rights']) <= set(
            rights if parent is None else plan[parent]['rights']))
        pending[k] = set(s['needs'])
    for k, s in plan.items():
        if s['parent'] is not None and s['join']:
            pending[s['parent']].add(k)
        seen = set()
        cur = k
        while cur is not None:
            check(cur not in seen)
            seen.add(cur)
            cur = plan[cur]['parent']
    # Independent results must not depend on a live ancestor.
    for k, deps in pending.items():
        def branch(x):
            while plan[x]['parent'] is not None and plan[x]['join']:
                x = plan[x]['parent']
            return x
        check(all(d in plan and branch(d) == branch(k) for d in deps))
        contributors = list(deps)
        visited = set()
        while contributors:
            d = contributors.pop()
            if d not in visited:
                check(plan[k]['reviewer'] != plan[d]['owner'])
                visited.add(d)
                contributors.extend(pending[d])
    graph = pending.copy()
    while graph:
        ready = {k for k, ds in graph.items() if not ds}
        check(ready)
        graph = {k: ds - ready for k, ds in graph.items() if k not in ready}
    return roots[0], pending


class Teams:
    def __init__(self, storage, project, plan, rights, clock=time.time):
        self.store, self.clock = storage, clock
        self.name = 'teams-' + digest(label(project))
        root, deps = validate(plan, rights)
        ids = {k: digest(project, k) for k in plan}
        nodes = {k: dict(s, id=ids[k], parentId=ids.get(s['parent']),
                         rootId=ids[root], waits=sorted(deps[k]), attempt=0,
                         state='offered' if k == root else 'planned') for k, s in plan.items()}
        self.policy = digest(plan)
        with storage.journal_lock(self.name, PERSISTENT):
            path = storage.path(self.name + '.json', PERSISTENT)
            if path.exists():
                check(self.snapshot()['policy'] == digest(plan))
            else:
                storage.write_json(path.name, dict(policy=digest(plan), nodes=nodes,
                    claims={}, events=[], receipts={}, turns={}), PERSISTENT)

    def snapshot(self):
        db = self.store.read_json(self.name + '.json', PERSISTENT)
        check(db and db['policy'] == self.policy)
        return db

    def _change(self, op, action):
        with self.store.journal_lock(self.name, PERSISTENT):
            db = self.snapshot()
            result = action(db)
            if result is False:
                return False
            for key, node in db['nodes'].items():
                check((key in db['claims']) == (node['state'] in ('running', 'stopping')))
            check(db['claims'].keys() <= db['nodes'].keys())
            self.store.write_json(self.name + '.json', db, PERSISTENT)
        try:
            Trace(self.store).write(op, 'teams', 'library', 'recorded', True,
                                    'contract', True, delivered=False)
        except OSError:
            pass  # Persistent history is authoritative.
        return result

    def offer(self, key, manager, resources):
        # Trusted adapter supplies the full pool of qualified principals.
        def action(db):
            n = db['nodes'][key]
            parent = db['nodes'][n['parent']]
            check(parent['owner'] == manager and parent['state'] == 'accepted')
            check(n['state'] == 'planned')
            busy = {c['actor'] for c in db['claims'].values()}
            idle = {a for a, state in resources.items() if state == 'idle' and a not in busy}
            selected = n['owner']
            if selected not in idle and (idle or selected in busy or
                                         resources.get(selected) != 'provisionable'):
                db['events'].append(['conflict', key, n['parent']])
                return None
            n['state'] = 'offered'
            db['events'].append(['offer', key, manager, selected])
            return n['id']
        return self._change('offer', action)

    def resolve(self, key, manager):
        def action(db):
            n = db['nodes'][key]
            check(n['state'] == 'blocked')
            check(manager == db['nodes'][n['parent'] or key]['owner'])
            n['state'] = 'accepted'
            db['events'].append(['retry', key, manager])
        return self._change('resolve', action)

    def accept(self, key, actor):
        def action(db):
            n = db['nodes'][key]
            check(n['owner'] == actor and n['state'] == 'offered')
            if n['parent'] is not None:
                check(db['nodes'][n['parent']]['state'] == 'accepted')
            n['state'] = 'accepted'
            db['events'].append(['accepted', key, actor])
        return self._change('accept', action)

    def reserve(self, key, actor, resources, ttl):
        def action(db):
            n = db['nodes'][key]
            check(actor == n['owner'] and n['state'] == 'accepted')
            check(type(ttl) is int and ttl > 0)
            check(all(db['nodes'][d]['state'] == 'closed' for d in n['waits']))
            check(all(child['state'] not in ('planned', 'offered') for child in db['nodes'].values()
                      if child['parent'] == key))
            observed = resources.get(actor)
            if observed not in ('idle', 'provisionable') or any(
                    c['actor'] == actor for c in db['claims'].values()):
                db['events'].append(['conflict', key, n['parent']])
                return None
            n['attempt'] += 1
            token = digest(n['id'], n['attempt'])
            db['claims'][key] = dict(actor=actor, token=token, until=self.clock()+ttl,
                                     mode=observed, pair=None)
            n['state'] = 'running'
            db['events'].append(['reserved', key, token, observed])
            return token
        return self._change('reserve', action)

    def bind(self, key, token, thread, turn):
        def action(db):
            c = db['claims'][key]
            pair = digest(label(thread), label(turn))
            check(token == c['token'] and not c['pair'] and pair not in db['turns'])
            c.update(pair=pair, thread=thread, turn=turn)
            db['turns'][pair] = dict(key=key, token=token)
            db['events'].append(['bound', key, pair])
        return self._change('bind', action)

    def completed(self, params, artifact=None):
        """Adapter passes only params of authenticated turn/completed."""
        turn = params['turn']
        pair = digest(label(params['threadId']), label(turn['id']))
        status = turn['status']
        check(status in ('completed', 'failed', 'interrupted'))
        check(artifact is None or re.fullmatch('[0-9a-f]{64}', artifact))

        def action(db):
            record = db['turns'].get(pair)
            check(record)
            if 'status' in record:
                check(record['status'] == status and record['artifact'] == artifact)
                return False
            key = record['key']
            n = db['nodes'][key]
            c = db['claims'].pop(key)
            check(c['token'] == record['token'])
            record.update(status=status, artifact=artifact)
            if n['state'] == 'stopping':
                n['state'] = 'cancelled'
            elif status == 'completed' and artifact:
                n.update(state='review', artifact=artifact)
            else:
                n['state'] = 'blocked'
            db['events'].append(['handoff', key, pair, status, artifact, n['parent']])
            return True
        return self._change('turn/completed', action)

    def review(self, key, actor, artifact, passed):
        def action(db):
            n = db['nodes'][key]
            check(n['state'] == 'review' and actor == n['reviewer'])
            check(n['artifact'] == artifact and type(passed) is bool)
            n['state'] = 'closed' if passed else 'blocked'
            if passed:
                db['receipts'][key] = dict(id=n['id'], owner=n['owner'],
                    reviewer=actor, artifact=artifact, done=n['done'])
            db['events'].append(['review', key, actor, artifact, passed, n['parent']])
        return self._change('review', action)

    def recover(self, key, token, observation, ttl=60):
        """Only definitive provider evidence may release an expired reservation."""
        def action(db):
            c = db['claims'][key]
            n = db['nodes'][key]
            check(c['token'] == token and self.clock() >= c['until'])
            if observation == 'never_started':
                check(not c['pair'])
                del db['claims'][key]
                n['state'] = 'cancelled' if n['state']=='stopping' else 'accepted'
            elif observation == 'active':
                check(c['pair'] and type(ttl) is int and ttl > 0)
                c['until'] = self.clock()+ttl
            else:
                check(observation == 'unknown')
            db['events'].append([observation, key, token, n['parent']])
        return self._change('recover', action)

    def cancel(self, key):
        """Return outstanding interrupts. An explicit stop covers the subtree."""
        def action(db):
            todo, outstanding = [key], []
            while todo:
                k = todo.pop()
                n = db['nodes'][k]
                todo.extend(i for i, child in db['nodes'].items() if child['parent']==k)
                if k in db['claims']:
                    n['state'] = 'stopping'
                    outstanding.append(db['claims'][k])
                elif n['state'] != 'closed':
                    n['state'] = 'cancelled'
            db['events'].append(['stop', key])
            return outstanding
        return self._change('stop', action)
