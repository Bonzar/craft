"""A request for availability is distinct from the job itself."""

from contextlib import closing
from copy import deepcopy
from pathlib import Path
import sqlite3
import tempfile
import unittest

from test_delivery import REV, action, capture, reviewed, uid, validate


class Consultation(unittest.TestCase):
    @staticmethod
    def colleague(i, availability='Принимает задачи'):
        link = f'[Написать в рабочий чат](https://chatgpt.com/local/{uid(i+100)})'
        return dict(id=uid(i), type='collectionItem', content=[dict(markdown=link)],
                    properties=dict(state='Работает', availability=availability))

    def setUp(self):
        self.cards = [self.colleague(1), self.colleague(2), self.colleague(3, 'По согласованию')]
        self.bindings = [dict(employee=uid(i), channel=uid(i+100), admitted=True)
                         for i in (1, 2, 3)]
        self.locations = {name: uid(i+10) for i, name in enumerate(
            ('space', 'contacts', 'guide', 'workguide', 'board', 'inbox', 'staff'))}
        self.snapshot = dict(people=self.cards, locations=self.locations, bindings=self.bindings,
                             complete=True, intake_head=uid(1), hr_contact=uid(2))
        self.manager = uid(101)
        self.cards[-1]['properties']['manager'] = {'reference': {'blockId': uid(1)}}
        self.direct = reviewed(self.snapshot)
        self.person = uid(3)
        self.t, self.c, self.s = uid(103), uid(200), uid(201)
        self.calls = []
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name)

    def send(self, config, op='send', *, key=None, at=5000, **options):
        return action(config, self.state, op, key or (self.t, self.c, self.s), at, interactive=True,
                      execute=capture(self.calls), **options)

    def ask(self, config, op='send', **options):
        return self.send(config, op, consult=True, sender=self.manager, **options)

    def test_unregistered_person_cannot_receive_a_message_with_any_work_flag(self):
        for op, flags in [('status', {}), ('send', {}), ('write', {}), ('send', dict(question=True)),
                          ('status', dict(assign=True)),
                          ('status', dict(review=True, no_notice=True, revision=REV))]:
            with self.subTest(op=op, flags=flags), self.assertRaisesRegex(ValueError, 'unregistered'):
                self.send(self.direct, op, **flags)
        self.assertFalse(self.calls)
        self.assertEqual(list(self.state.iterdir()), [])

    def consult_only(self):
        self.bindings[-1].update(scope='consult', manager=uid(1))
        return reviewed(self.snapshot)

    def test_explicit_grant_allows_only_a_question_before_assignment(self):
        limited = self.consult_only()
        self.assertEqual(limited, {**self.direct, 'consult': {self.t: self.manager}})
        self.assertEqual(self.ask(limited, 'status'), 'ready')
        self.assertEqual(self.ask(limited), 'deliver')
        self.assertEqual(self.ask(limited, 'status', outcome=True), 'accepted')
        self.assertEqual(self.ask(limited), 'recorded')
        self.assertEqual(self.ask(limited, repeat=True), 'deliver')
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.calls[0], self.calls[1])
        to, body = self.calls[0]
        self.assertEqual(to, self.t)
        self.assertNotIn(self.c, body)
        self.assertEqual(body.count('craftdocs://'), 1)
        self.assertIn('blockId=' + self.s + ')', body)
        self.assertNotIn('К действию', body)
        self.assertNotIn('отметь начало', body)
        with closing(sqlite3.connect(self.state / 'handover.sqlite')) as db:
            for table in ('worker_route', 'assignment_epoch', 'notice_target', 'review_target'):
                self.assertEqual(db.execute('SELECT count(*) FROM ' + table).fetchone()[0], 0)

    def test_grant_does_not_open_a_work_address(self):
        limited = self.consult_only()
        for op, flags in [('send', {}), ('status', dict(assign=True)), ('send', dict(question=True)),
                          ('write', dict(read_note=lambda: 'Работай.')),
                          ('write', dict(consult=True, sender=self.manager)),
                          ('send', dict(consult=True, sender=self.manager, assign=True)),
                          ('send', dict(consult=True, sender=self.manager, question=True)),
                          ('status', dict(consult=True, sender=self.manager, owner=uid(102),
                                          revision=REV, review=True))]:
            with self.subTest(op=op, flags=flags), self.assertRaises(ValueError):
                self.send(limited, op, **flags)
        self.assertFalse(self.calls)
        self.assertEqual(list(self.state.iterdir()), [])

    def test_no_automatic_admission_or_delegation(self):
        with self.assertRaises(ValueError):
            self.ask(self.direct)
        limited = self.consult_only()
        for pair in [(uid(101), self.c, self.s), (self.t, self.c, self.c),
                     (self.t, uid(203), uid(203).upper())]:
            with self.assertRaises(ValueError):
                self.ask(limited, key=pair)
        for k, page in self.locations.items():
            if k == 'space':
                continue
            for route in [(self.t, page, self.s), (self.t, self.c, page.upper())]:
                with self.subTest(route=route), self.assertRaises(ValueError):
                    self.ask(limited, key=route)
        with self.assertRaises(ValueError):
            self.send(limited, 'status', key=(uid(101), self.c, self.c),
                      assign=True, owner=self.t, revision=REV)
        with self.assertRaises(ValueError):
            self.send(limited, 'status', key=(uid(101), self.c, self.c), pending_for=self.t)
        self.assertFalse(self.calls)
        self.assertEqual(list(self.state.iterdir()), [])

    def test_invalid_and_conflicting_bindings_fail_closed(self):
        for invalid in (None, [], self.t, [self.t], {}, {self.t: self.t}, {self.t: uid(981)},
                        {uid(101): uid(102)}, {'unknown': uid(101)}, {self.t: None}):
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                validate({**self.direct, 'consult': invalid})
        self.consult_only()
        for edit in ({'admitted': False}, {'channel': uid(400)}, {'scope': None}, {'scope': 'task'},
                     {'manager': uid(2)}, {'manager': None}):
            bad = deepcopy(self.snapshot)
            bad['bindings'][-1].update(edit)
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                reviewed(bad)
        for edit in ({'state': None}, {'state': 'Завершил работу'}, {'availability': 'Принимает задачи'}):
            bad = deepcopy(self.snapshot)
            bad['people'][-1]['properties'].update(edit)
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                reviewed(bad)
        for edit in (dict(intake_head=self.person), dict(hr_contact=self.person),
                     dict(bindings=self.bindings + [self.bindings[-1]]),
                     dict(locations={**self.locations, 'consult': {self.t: self.manager}})):
            with self.assertRaises(ValueError):
                reviewed({**self.snapshot, **edit})

    def test_admission_transfer_and_departure_are_separate_decisions(self):
        limited = self.consult_only()
        with self.assertRaises(ValueError):
            reviewed({**self.snapshot, 'change': {'consult': {self.t: self.manager}}}, self.direct)
        self.assertEqual(reviewed({**self.snapshot, 'joining': self.person}, self.direct), limited)
        self.ask(limited)
        self.cards[-1]['properties']['availability'] = 'Принимает задачи'
        self.bindings[-1].pop('scope')
        self.bindings[-1].pop('manager')
        direct = reviewed(self.snapshot)
        with self.assertRaises(ValueError):
            reviewed({**self.snapshot, 'joining': self.person}, limited)
        with self.assertRaises(ValueError):
            reviewed({**self.snapshot, 'change': {}}, limited)
        # Revoking permission to ask never grants permission to assign.
        for incomplete in ({'set': {'consult': []}}, {'consult': {self.t: None}},
                           {'add': [self.t]}):
            with self.assertRaises(ValueError):
                reviewed({**self.snapshot, 'change': incomplete}, limited)
        promote = {'add': [self.t], 'consult': {self.t: None}}
        self.assertEqual(reviewed({**self.snapshot, 'change': promote}, limited), direct)
        self.assertEqual(self.send(direct, 'status', outcome=True), 'ready')
        self.assertEqual(self.send(direct, 'status', assign=True).split()[0], 'ready')
        self.assertEqual(self.send(direct), 'deliver')
        self.cards[-1]['properties']['availability'] = 'По согласованию'
        self.bindings[-1].update(scope='consult', manager=uid(1))
        limit = {'remove': [self.t], 'consult': {self.t: self.manager}}
        self.assertEqual(reviewed({**self.snapshot, 'change': limit}, direct), limited)
        self.assertEqual(self.ask(limited, 'status', outcome=True), 'accepted')
        self.cards[-1]['properties']['state'] = 'Завершил работу'
        self.bindings.pop()
        for deletion in ({'remove': [self.t]}, promote):
            with self.assertRaises(ValueError):
                reviewed({**self.snapshot, 'change': deletion}, limited)
        remove = {'consult': {self.t: None}}
        retired = reviewed({**self.snapshot, 'change': remove}, limited)
        self.assertEqual(retired, self.direct)
        with self.assertRaises(ValueError):
            self.ask(retired, repeat=True)
        self.assertEqual(len(self.calls), 2)

    def test_question_does_not_erase_an_active_assignment_or_warning(self):
        limited = self.consult_only()
        route = (uid(101), self.c, self.c)
        opts = dict(assign=True, owner=uid(102), revision=REV)
        token = self.send(limited, 'status', key=route, **opts).split()[1]
        self.assertEqual(self.send(limited, key=route, snapshot=token, **opts), 'deliver')

        def state():
            with closing(sqlite3.connect(self.state / 'handover.sqlite')) as db:
                return [db.execute('SELECT * FROM ' + name).fetchall() for name in
                        ('notice_target', 'worker_route', 'assignment_epoch')]

        before = state()
        self.assertTrue(all(before))
        self.ask(limited)
        self.assertEqual(before, state())
        self.assertEqual(self.send(limited, 'status', key=route, outcome=True), 'accepted')

    def test_unknown_submission_is_retriable_with_same_references(self):
        from test_delivery import delivery

        limited = self.consult_only()
        route = self.t, self.c, self.s

        def lost(target, body):
            self.calls.append((target, body))
            raise delivery.SubmissionUncertain('opened')

        with self.assertRaises(delivery.SubmissionUncertain):
            action(limited, self.state, 'send', route, 5000, interactive=True,
                   execute=lost, consult=True, sender=self.manager)
        self.assertEqual(self.ask(limited, 'status', outcome=True), 'uncertain')
        self.assertEqual(self.ask(limited, 'status'), 'ready')
        self.assertEqual(self.ask(limited, at=5005), 'deliver')
        self.assertEqual(self.calls[0], self.calls[1])
        self.assertEqual(self.ask(limited, 'status', at=5020, elapsed=True), 'recorded 20')

    def test_pause_and_release_guard_apply_even_to_a_consultation(self):
        limited = self.consult_only()
        self.assertEqual(self.ask(limited, can_launch=lambda: False), 'unavailable')
        (self.state / 'paused').touch()
        self.assertEqual(self.ask(limited, repeat=True), 'paused')
        self.assertFalse(self.calls)
        self.assertEqual(self.ask(limited, 'status', outcome=True), 'ready')

    def test_only_declared_manager_can_route_a_new_availability_question(self):
        limited = self.consult_only()
        for sender in (None, uid(102), self.t, uid(901)):
            with self.subTest(sender=sender), self.assertRaises(ValueError):
                self.send(limited, consult=True, sender=sender)
        self.assertFalse(self.calls)
        self.assertEqual(self.ask(limited), 'deliver')
        self.assertIn('руководител', self.calls[0][1])
        self.assertIn('авторство', self.calls[0][1])

    def test_transfer_requires_both_sources_and_new_question_address(self):
        prior = self.consult_only()
        self.ask(prior)
        transfer = {'consult': {self.t: uid(102)}}
        approved = {**self.snapshot, 'change': transfer}
        self.cards[-1]['properties']['manager']['reference']['blockId'] = uid(2)
        with self.assertRaises(ValueError):
            reviewed(approved, prior)
        self.bindings[-1]['manager'] = uid(2)
        with self.assertRaises(ValueError):
            reviewed({**self.snapshot, 'change': {}}, prior)
        changed = reviewed(approved, prior)
        with self.assertRaises(ValueError):
            self.ask(changed, repeat=True)
        self.assertEqual(self.send(changed, 'status', consult=True, sender=uid(102)), 'ready')
        self.assertEqual(self.send(changed, consult=True, sender=uid(102)), 'deliver')
        self.assertEqual(len(self.calls), 2)

    def test_clarification_is_not_an_availability_request_or_a_new_assignment(self):
        limited = self.consult_only()
        for flags in (dict(sender=None), dict(sender=uid(962)), dict(sender=self.t),
                      dict(sender=self.manager, consult=True), dict(sender=uid(102), assign=True)):
            with self.subTest(flags=flags), self.assertRaises(ValueError):
                self.send(limited, clarify=True, **flags)
        self.assertEqual(self.send(limited, clarify=True, sender=uid(102)), 'deliver')
        self.assertEqual(self.ask(limited, 'status'), 'ready')
        self.assertEqual(len(self.calls), 1)
        body = self.calls[0][1]
        self.assertEqual(body.count('craftdocs://'), 1)
        self.assertIn('принят', body)
        self.assertIn('участник', body)
        self.assertNotIn('готов помочь', body)
        self.assertNotIn('К действию', body)

    def test_participants_on_limited_intake_can_clarify_in_either_direction(self):
        # No right to take on new work follows from a shared question.
        self.consult_only()
        other = uid(104)
        colleague = self.colleague(4, 'По согласованию')
        self.cards.append(colleague)
        self.bindings.append(dict(employee=uid(4), channel=other, admitted=True, scope='consult'))
        for manager in (1, 2):
            self.bindings[-1]['manager'] = uid(manager)
            colleague['properties']['manager'] = {'reference': {'blockId': uid(manager)}}
            linked = reviewed(self.snapshot)
            for a, b in [(self.t, other), (other, self.t)]:
                with self.subTest(manager=manager, sender=a, target=b):
                    key = b, self.c, uid(300 + manager)
                    q = dict(key=key, sender=a, clarify=True)
                    self.assertEqual(self.send(linked, 'status', **q), 'ready')
                    self.assertEqual(self.send(linked, **q), 'deliver')
                    self.assertEqual(self.send(linked, 'status', outcome=True, **q), 'accepted')
                    self.assertEqual(self.send(linked, repeat=True, **q), 'deliver')
                    self.assertEqual(self.calls[-1], self.calls[-2])
                    to, body = self.calls[-1]
                    self.assertEqual(to, b)
                    self.assertEqual(body.count('craftdocs://'), 1)
                    self.assertIn('blockId=' + key[-1] + ')', body)
                    self.assertIn('принят', body)
                    self.assertNotIn('К действию', body)
                    for rejected in [dict(consult=True, sender=a), dict(assign=True),
                                     dict(sender=a, clarify=True, review=True)]:
                        with self.assertRaises(ValueError):
                            self.send(linked, key=key, **rejected)
        self.assertEqual(len(self.calls), 8)
        self.bindings.pop()
        withdrawn = reviewed(self.snapshot)
        for a, b in [(self.t, other), (other, self.t)]:
            with self.assertRaises(ValueError):
                self.send(withdrawn, key=(b, self.c, uid(302)), sender=a, clarify=True, repeat=True)
        self.assertEqual(len(self.calls), 8)

    def test_clarification_from_limited_to_direct_keeps_the_same_limits(self):
        linked = self.consult_only()
        q = dict(key=(uid(102), self.c, self.s), sender=self.t, clarify=True)
        for card in (self.locations['inbox'], self.locations['staff']):
            for dest in (uid(101), uid(102)):
                with self.assertRaises(ValueError):
                    self.send(linked, key=(dest, card, self.s), sender=self.t, clarify=True)
        for invalid in (dict(sender=self.t), dict(consult=True, sender=self.t),
                        dict(clarify=True, sender=uid(101)), dict(clarify=True, sender=uid(998)),
                        dict(clarify=True, sender=self.t, question=True)):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.send(linked, key=q['key'], **invalid)
        with self.assertRaises(ValueError):
            self.send(linked, 'write', read_note=lambda: 'Измени срок', **q)
        self.assertFalse(self.calls)
        self.assertEqual(self.send(linked, 'status', **q), 'ready')
        self.assertEqual(self.send(linked, **q), 'deliver')
        self.assertEqual(self.send(linked, 'status', outcome=True, **q), 'accepted')
        self.assertEqual(self.send(linked, **q), 'recorded')
        self.assertEqual(self.send(linked, repeat=True, **q), 'deliver')
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.calls[0], self.calls[1])
        self.assertEqual(self.calls[0][1].count('craftdocs://'), 1)
        self.assertIn('принят', self.calls[0][1])
        self.assertNotIn('К действию', self.calls[0][1])
        self.assertEqual(self.send(linked, 'status', key=q['key'], question=True), 'ready')
        with self.assertRaises(ValueError):
            self.send(self.direct, repeat=True, **q)

    def test_missing_or_paused_manager_fails_even_with_a_signed_question(self):
        self.consult_only()
        for edit in (dict(), {'manager': None}, {'manager': {'reference': None}},
                     {'manager': {'reference': {'blockId': uid(9)}}}):
            bad = deepcopy(self.snapshot)
            fields = bad['people'][-1]['properties']
            fields.pop('manager')
            fields.update(edit)
            with self.assertRaises(ValueError):
                reviewed(bad)
        self.cards[0]['properties']['state'] = 'Завершил работу'
        with self.assertRaises(ValueError):
            reviewed({**self.snapshot, 'intake_head': uid(2)})
