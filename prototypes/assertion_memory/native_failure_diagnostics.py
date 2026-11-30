"""Bounded diagnostic projection for the existing Base worker log."""
from itertools import islice

_CATEGORIES = frozenset((
    'contextWindowExceeded','sessionBudgetExceeded','usageLimitExceeded',
    'apiKeySpendLimitExceeded','projectSpendLimitExceeded','organizationSpendLimitExceeded',
    'rateLimitExceeded','flexUnavailable','serverOverloaded','modelNotFound',
    'policyCapacityUnavailable','cyberPolicy','bioPolicy','misalignmentPolicyViolation',
    'tooManyDenials','internalServerError','unauthorized','badRequest','threadRollbackFailed',
    'sandboxError','other','inferenceHookDenied','httpConnectionFailed','responseStreamConnectionFailed',
    'responseStreamDisconnected','responseTooManyFailedAttempts',
))
_REASONS = (
    'provider_outcome_uncertain','completion_turn_mismatch','provider_turn_failed',
    'provider_turn_interrupted','completion_status_unexpected','unsettled_final',
    'completion_missing','process_lost','transport_deadline','transport_eof',
    'rpc_rejected_or_out_of_order','invalid_json',
)
_WITH_HTTP = frozenset(('httpConnectionFailed','responseStreamConnectionFailed',
                         'responseStreamDisconnected','responseTooManyFailedAttempts'))


def _enum(value, allowed):
    return value if type(value) is str and value in allowed else 'unknown'


def _status(code):
    return code if type(code) is int and 100 <= code <= 599 else None


def _terminal(observation):
    category, code = 'unknown', None
    value = observation.get('terminal_category')
    if type(value) is str:
        name, sep, suffix = value.partition(':')
        category = _enum(name, _CATEGORIES)
        if sep and category in _WITH_HTTP and len(suffix)==3 and suffix.isascii() and suffix.isdecimal():
            code = _status(int(suffix))
    return {'status':_enum(observation.get('terminal_status'), ('failed','completed','interrupted')),
            'category':category,'http_status':code}


def native_failure_log_record(failure):
    get = failure.get if type(failure) is dict else {}.get
    observation = get('observation')
    observation = observation if type(observation) is dict else {}
    counters = get('counters')
    errors = []
    if type(counters) is dict:
        for key,count in islice(counters.items(), 16):
            if type(key) is not tuple or len(key)!=5 or type(count) is not int or count<1:
                continue
            event,category,code,will_retry,detail = key
            if event!='error':
                continue  # terminal has its own exact receipt
            category = _enum(category,_CATEGORIES)
            errors.append({'category':category,
                           'http_status':_status(code) if category in _WITH_HTTP else None,
                           'will_retry':will_retry if type(will_retry) is bool else None,
                           'count':min(count,1000),
                           'detail':_enum(detail,('request_timeout',))
                           if category=='responseStreamDisconnected' and will_retry is True else 'unknown'})
    return {'role':_enum(get('role'),('generator','reviewer')),
            'operation':_enum(get('operation'),('construct','research','verify','repair',
                  'followup_draft','followup_verify')),
            'stage':_enum(get('stage'),('native_turn','json_decode')),
            'reason':_enum(get('reason'),_REASONS),
            'terminal':_terminal(observation),
            'thread_window_ws_to_https':'observed' if observation.get('ws_to_https_observed') is True else 'unknown',
            'matched_turn_errors':errors}

def stock_transport_log_record(counters):
    """Per failing App Server process only; never assert per-turn attribution."""
    if type(counters) is not list:
        return {'scope':'failed_session', 'state':'unknown', 'counts':[]}
    # At most all valid fields: WS connect and HTTP request each allow 500
    # statuses + unknown, WS send and prewarm 3 each. Bound the warning output.
    counts=[]
    for row in counters:
        if type(row) is not dict:
            continue
        stage, transport, kind, status, count = (row.get(k) for k in
            ('stage','transport','statusType','status','count'))
        if not (type(count) is int and 1 <= count <= 65535):
            continue
        pair=(stage,transport)
        if pair in (('connect','ws'),('request','http')):
            valid=(kind=='http_status' and type(status) is int and 100 <= status <= 599
                   or kind=='unknown' and status is None)
        elif pair==('request','ws'):
            valid=kind=='ws_send' and status in ('sent','failed','unknown')
        else:
            valid=(pair==('prewarm','unknown') and kind=='startup'
                   and status in ('ready','failed','unknown'))
        if not valid:
            continue
        counts.append({'stage':stage, 'transport':transport, 'statusType':kind,
                       'status':status, 'count':count})
        if len(counts)>32:
            return {'scope':'failed_session','state':'truncated','counts':counts[:32]}
    return {'scope':'failed_session','state':'observed' if counts else 'no_counter','counts':counts}
