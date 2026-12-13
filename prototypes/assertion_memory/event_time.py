"""Evidence-bound event time, separate from the utterance and knowledge clocks."""
from datetime import date, datetime
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

FIELD = 'event_time'
DATE = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}')
TIME = re.compile(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]')
SCHEMA = {
    'anyOf': [{'type': 'null'}, {
        'type': 'object', 'additionalProperties': False,
        'properties': {
            'basis_option': {'type': 'integer'},
            'anchor': {'type': 'string', 'enum': ['utterance-day', 'stated']},
            'local_date': {'type': ['string', 'null']},
            'local_time': {'type': ['string', 'null']},
            'timezone': {'type': ['string', 'null']},
            'part_of_day': {'type': ['string', 'null']},
        },
        'required': ['basis_option', 'anchor', 'local_date', 'local_time', 'timezone', 'part_of_day'],
    }],
}
RULES = (
    ' Return event_time=null for habitual/general statements or unknown absolute dates. For a particular '
    'occurrence, cite an already selected support option bearing its temporal evidence. If a relative '
    'expression, an unqualified part of the dialogue day, or the sequence of messages establishes '
    'that the occurrence is happening during the conversation, use anchor=utterance-day and '
    'local_date=null and timezone=null. No explicit time word is required. The timestamp alone or '
    'present-tense wording alone does not date a general statement or an undated recollection. '
    'Code uses the cited utterance timestamp in the sender calendar, never the '
    'ingestion date. Use anchor=stated and a calendar date for an explicit different day or other '
    'resolved temporal context including a previously established dated occurrence. State the exact '
    'local_time only when evidence supplies it, otherwise use part_of_day if known. Use timezone only for an explicitly supported IANA zone or UTC; otherwise leave it null. Retain all date '
    'and time qualifiers in the thought text. Do not infer that the utterance clock is the event time. '
    'Do not apply an event date to unrelated claims.'
)

def is_calendar_day(value):
    if not isinstance(value, str) or not DATE.fullmatch(value):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def bind(proposal, selected_options, catalog):
    """Only an actually selected evidence option may supply temporal context."""
    if proposal is None:
        return None
    if (type(proposal) is not dict or set(proposal) != set(SCHEMA['anyOf'][1]['required'])
            or type(proposal['basis_option']) is not int
            or proposal['basis_option'] not in selected_options):
        raise ValueError('event time must cite a selected evidence option')
    anchor, day, time, part = (proposal[k] for k in ('anchor', 'local_date', 'local_time', 'part_of_day'))
    fragment = catalog.fragments[proposal['basis_option']]
    record = catalog.records[fragment.record_index]
    source = record.get('origin') or {}
    zone = proposal['timezone'] or source.get('timezone')
    if zone:
        try:
            tz = ZoneInfo(zone)
        except (TypeError, ZoneInfoNotFoundError):
            if proposal['timezone'] is not None:
                raise ValueError('invalid explicit event timezone')
            zone, tz = None, None
    else:
        tz = None
    if anchor == 'utterance-day':
        if day is not None or proposal['timezone'] is not None:
            raise ValueError('utterance-relative day must not carry a model-selected date')
        stamp = source.get('source_message_at')
        if not stamp or not tz:
            return None
        instant = datetime.fromisoformat(stamp.replace('Z', '+00:00'))
        if instant.utcoffset() is None:
            return None
        day = instant.astimezone(tz).date().isoformat()
    elif anchor != 'stated':
        raise ValueError('unknown event-time anchor')
    if not is_calendar_day(day):
        raise ValueError('event date must be an ISO calendar day')
    if time is not None and (not isinstance(time, str) or not TIME.fullmatch(time)):
        raise ValueError('event time must be a local hour and minute')
    if part is not None and (not isinstance(part,str) or not part.strip() or len(part)>64):
        raise ValueError('invalid part of day')
    return {'date': day, 'time': time, 'timezone': zone, 'part_of_day': part}

def project(metadata):
    event = metadata.get(FIELD)
    if not isinstance(event, dict) or not event.get('date'):
        return {'valid_at': None, 'valid_precision': 'unknown'}
    day, time, zone = event['date'], event.get('time'), event.get('timezone')
    if time and zone:
        stamp = datetime.fromisoformat(day+'T'+time).replace(tzinfo=ZoneInfo(zone))
        return {'valid_at': stamp.isoformat(), 'valid_precision': 'minute', FIELD: event}
    return {'valid_at': day, 'valid_precision': 'day', FIELD: event}

def different_days(left, right):
    """Only a known calendar disagreement is a deterministic negative."""
    return bool(left and right and left.get('date') and right.get('date')
                and left.get('timezone') == right.get('timezone')
                and left['date'] != right['date'])
