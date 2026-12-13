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
    'native_slot_result','native_missing_approval','native_source_draft_revision',
    'source_revision_empty','source_revision_many','source_revision_dated','source_revision_nonlocal_span',
    'source_revision_group_admission','source_revision_group_review',
    'source_revision_group_child_repair','source_revision_group_unchanged',
    'source_revision_fixed_question_changed','source_revision_unchanged_text',
    'source_revision_fixed_label_contract','source_revision_repair_draft_contract',
    'source_revision_repair_cardinality','source_revision_repair_missing_primary',
    'source_revision_repair_wire','source_revision_structure_wire','source_revision_verify_contract',
    'source_revision_verify_unresolved','source_revision_coverage_wire','source_revision_coverage_exhausted',
    'wire_ack_without_terminal','atomic_publish'))
_VERDICT_CATEGORIES=frozenset(('root_shape','expected_object','enum','yes_fields','no_fields',
    'expected_string_or_null','over_limit','not_printable_text','yes_mechanically_disallowed'))
_MECHANICAL=frozenset(('ready','assertion_candidate_unexpected','assertion_candidate_unavailable',
    'assertion_cause_unavailable','assertion_snapshot_stale','source_create_incomplete_basis',
    'source_question_repeat_label_unusable','source_question_repeat_target_changed',
    'source_question_repeat_incomplete_basis'))
_CHECK_OUTCOMES=frozenset(('yes','no','invalid','stale_after','packet_changed'))
_CHECK_DISPOSITIONS=frozenset(('approved','checker_no','no_feedback','catalog_changed_before_repair',
    'repair_unchanged','draft_revision_required','lease_changed_after_yes','cause_not_member_after_yes','basis_mismatch_after_yes'))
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
    checks: list = field(default_factory=list, repr=False)
    plans: dict = field(default_factory=dict, repr=False)
    group_checks: list = field(default_factory=list, repr=False)
    review_disagreements: list = field(default_factory=list, repr=False)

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
            logging.WARNING if attempt.terminal!='completed' or attempt.review_disagreements else logging.INFO,
            'Base batch attempt: %s',json.dumps({key:getattr(attempt,key) for key in
                ('id','batch','slot','route','admission','step','terminal','code','checker_category','checks')}
                | ({'group_checks':attempt.group_checks} if attempt.group_checks else {})
                | ({'review_disagreements':attempt.review_disagreements} if attempt.review_disagreements else {}),
                separators=(',',':'),sort_keys=True))


def plan(slot,route,admission):
    active=_current.get()
    if (active is not None and type(slot) is int and 0<=slot<128
            and route in _ROUTES and admission in _ADMISSIONS):
        active.plans[slot]=(route,admission)
        active.checks=[]
        active.slot=slot;active.route=route;active.admission=admission;active.step='plan_selected';active.checker_category=None


def publication(slot=None):
    active=_current.get()
    if active is not None:
        active.slot=slot
        active.route,active.admission=active.plans.get(slot,(None,None))
        active.step='atomic_publish';active.checker_category=None;active.checks=[]


def boundary(label):
    active=_current.get()
    if active is not None and label in _STEPS:
        if active.step=='wire_ack_without_terminal' and label.startswith('source_revision_'):
            return
        if label=='native_missing_approval' and active.step in (
                'native_checker_envelope','native_checker_snapshot','wire_ack_without_terminal'):
            return
        active.step=label



def checker_envelope(category):
    active=_current.get()
    if active is not None:
        active.step='native_checker_envelope'
        active.checker_category=category if category in _VERDICT_CATEGORIES else None


def checker_started(action, mechanical):
    active=_current.get()
    if active is None or active.route!='native_checked' or len(active.checks)>=2:
        return None
    row={'action':action if action in ('new','repeat') else None,
         'mechanical':mechanical if mechanical in _MECHANICAL else None,
         'outcome':None,'disposition':None}
    active.checks.append(row)
    return row


def checker_outcome(row, outcome):
    if row is not None and outcome in _CHECK_OUTCOMES:
        row['outcome']=outcome


def checker_disposition(disposition):
    active=_current.get()
    if (active is not None and active.route=='native_checked' and active.checks
            and disposition in _CHECK_DISPOSITIONS):
        active.checks[-1]['disposition']=disposition

def recovered_child_check(round_number, member, outcome, *, reason=None, basis_count=None):
    """Scoped trace remains visible after atomic rollback and normal check caps."""
    active=_current.get()
    if (active is None or len(active.group_checks)>=16 or round_number not in (0,1)
            or type(member) is not int or member<0 or outcome not in ('yes','no')
            or type(basis_count) is not int or basis_count<1):
        return
    from .batch_failure_reason import ADVISORY_REASONS
    active.group_checks.append(dict(slot=active.slot,round=round_number,member=member,
        outcome=outcome,reason=reason if reason in ADVISORY_REASONS else None,basis_count=basis_count))


def review_disagreement(slot, lane, reasons):
    active = _current.get()
    if active is None or len(active.review_disagreements) >= 128:
        return
    from .source_review_observations import _REASON_CODES, _REVIEW_LANES
    if (type(slot) is int and 0 <= slot < 128 and lane in _REVIEW_LANES
            and reasons and not set(reasons)-_REASON_CODES):
        active.review_disagreements.append(dict(slot=slot,lane=lane,
            step=active.step if lane=='native_checked' else None,reasons=list(dict.fromkeys(reasons))))
