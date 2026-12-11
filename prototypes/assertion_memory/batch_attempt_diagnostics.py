"""One safe terminal diagnostic per ordinary Base batch dispatch."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import json
import logging
import re
from uuid import uuid4

_current=ContextVar('base_batch_attempt_diagnostic',default=None)
_ROUTES=frozenset(('ordinary','native_checked','empty'))
_ADMISSIONS=frozenset(('checked_disabled','not_single','dated','nonlocal_span','checked','no_drafts'))
_STEPS=frozenset(('plan_selected','ordinary_source_binding','ordinary_prepare','ordinary_research',
    'ordinary_reviewer','ordinary_result','native_slot_admission','native_snapshot','native_main_wire',
    'native_checker_wire','native_checker_envelope','native_checker_snapshot','native_repair_unchanged',
    'native_slot_result','native_missing_approval','wire_ack_without_terminal','atomic_publish'))
_VERDICT_CATEGORIES=frozenset(('root_shape','expected_object','enum','yes_fields','no_fields',
    'expected_string_or_null','over_limit','not_printable_text','yes_mechanically_disallowed'))
_BOUNDED_CODE=re.compile(r'[a-zA-Z0-9_]{1,90}\Z')


@dataclass
class Attempt:
    id: str
    batch: str
    slot: int | None = None
    route: str | None = None
    admission: str | None = None
    step: str | None = None
    terminal: str = 'terminal_write_unconfirmed'
    code: str | None = None
    checker_category: str | None = None
    plans: dict = field(default_factory=dict, repr=False)

    def finish(self,state,code):
        self.terminal=state if state in ('completed','blocked') else 'terminal_write_unconfirmed'
        self.code=code if type(code) is str and _BOUNDED_CODE.fullmatch(code) else None


@contextmanager
def capture_attempt(batch):
    attempt=Attempt(uuid4().hex,batch)
    token=_current.set(attempt)
    try:
        yield attempt
    finally:
        _current.reset(token)
        # The caller's outcome transaction has either committed or unwound.
        # Never include exception text, model outputs, spans or token values.
        logging.getLogger(__name__).log(
            logging.WARNING if attempt.terminal!='completed' else logging.INFO,
            'Base batch attempt: %s',json.dumps({key:getattr(attempt,key) for key in
                ('id','batch','slot','route','admission','step','terminal','code','checker_category')},separators=(',',':'),sort_keys=True))


def plan(slot,route,admission):
    active=_current.get()
    if (active is not None and type(slot) is int and 0<=slot<128
            and route in _ROUTES and admission in _ADMISSIONS):
        active.plans[slot]=(route,admission)
        active.slot=slot;active.route=route;active.admission=admission;active.step='plan_selected';active.checker_category=None


def publication(slot=None):
    active=_current.get()
    if active is not None:
        active.slot=slot
        active.route,active.admission=active.plans.get(slot,(None,None))
        active.step='atomic_publish';active.checker_category=None


def boundary(label):
    active=_current.get()
    if active is not None and label in _STEPS:
        if label=='native_missing_approval' and active.step in (
                'native_checker_envelope','native_checker_snapshot','wire_ack_without_terminal'):
            return
        active.step=label



def checker_envelope(category):
    active=_current.get()
    if active is not None:
        active.step='native_checker_envelope'
        active.checker_category=category if category in _VERDICT_CATEGORIES else None
