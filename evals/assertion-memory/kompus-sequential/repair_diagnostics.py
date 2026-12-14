"""Aggregate repair reasons from the exact disposable current eval database."""
from collections import Counter

TASKS={
    'Plan thought meanings for linking':'meaning_plan',
    'Find useful shared thought question':'final_classification',
    'Construct thought':'construction',
    'Verify thought':'verification',
}
REASONS={
    'thought model returned invalid JSON':'invalid_json',
    'thought model must return an object':'root_not_object',
    'thought model returned unexpected fields':'unexpected_fields',
    'expected bounded thought meaning plan':'meaning_plan_shape',
    'too many thought meaning levels':'meaning_plan_too_many_levels',
    'invalid planned thought meaning':'meaning_plan_item_shape',
    'parts must precede broader queries':'meaning_plan_order',
    'invalid bounded thought meaning text':'meaning_plan_item_text',
    'thought missing source meaning must contain semantic text':'missing_source_meaning_text',
    'expected bounded ordinary subject questions':'subjects_shape_or_count',
    'invalid ordinary subject intent':'subject_item_shape',
    'invalid ordinary subject question':'subject_question_invalid',
    'invalid ordinary subject title':'subject_title_invalid',
    'invalid ordinary subject meaning':'subject_meaning_invalid',
    'ordinary subject requires exact offered grounds':'subject_grounds_invalid',
    'ordinary subject requires changed evidence':'subject_grounds_not_changed',
    'ordinary subject grounds must be on a confirmed relation':'subject_grounds_unrelated',
    'ordinary subject matches must be existing questions':'subject_existing_not_question',
    'invalid existing subject option':'subject_existing_out_of_range',
    'subject target must be an offered integer or null':'subject_existing_not_integer',
    'subject target cannot also be a ground':'subject_existing_as_ground',
    'subject target was not offered':'subject_existing_out_of_range',
    'semantic classification must specify relations':'relations_required',
    'semantic relation must have two offered options and meaning':'relation_shape',
    'thought relation meaning must contain semantic text':'relation_meaning_invalid',
    'semantic relation must cite offered options':'relation_endpoint_out_of_range',
    'semantic relation must connect a distinct pair once':'relation_not_unique',
    'semantic links must go from changed to existing offered thoughts':'relation_direction_invalid',
    'reuse must select one offered thought without proposing a new question':'reuse_invalid',
    'refresh classification must specify affected candidates':'refresh_candidates_required',
    'affected candidates must use offered refresh options':'refresh_candidate_out_of_range',
    'refresh requires a confirmed semantic link':'refresh_link_missing',
    'thought question must contain semantic text':'question_text_invalid',
    'thought text must contain semantic text':'thought_text_invalid',
}
# If a later validator emits one of these published reason codes directly,
# accept only the exact finite set. No arbitrary reason strings are printed.
CODE_SET=frozenset(REASONS.values())

def classify(reason,redacted=False):
    if not isinstance(reason,str):
        return 'redacted' if redacted else 'unclassified_static_reason'
    return REASONS.get(reason,reason if reason in CODE_SET else
                       ('redacted' if redacted else 'unclassified_static_reason'))

def summary(db):
    tables={n for n, in db.execute('SELECT name FROM sqlite_schema WHERE type=?',('table',))}
    if not {'memory_thought_runs','memory_thought_trace_events'}<=tables:
        return {'trace_available':False,'repairs':[]}
    rows=Counter()
    for operation, task, attempt, reason, redacted in db.execute(
        """SELECT r.operation,json_extract(e.data,'$.details.task'),
                  json_extract(e.data,'$.details.attempt'), json_extract(e.data,'$.details.reason'),
                  json_extract(e.data,'$.details.redacted')
           FROM memory_thought_trace_events e JOIN memory_thought_runs r ON r.id=e.run_id
           WHERE e.stage='model_contract_repair'"""):
        work=operation if operation in ('source','consolidate','refresh') else 'other'
        at=attempt if type(attempt) is int and 1<=attempt<=2 else 0
        rows[(work,TASKS.get(task,'other'),at,classify(reason,redacted is True or redacted==1))]+=1
    return {'trace_available':True,'repairs':[
        dict(work=w,task=t,attempt=a,reason=r,count=n)
        for (w,t,a,r),n in sorted(rows.items())]}
