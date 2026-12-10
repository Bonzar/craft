"""Loopback Visual origin for immutable assets and optional TEST Base queue reads."""
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
from ipaddress import IPv4Address, IPv4Network
import json
import os
from pathlib import Path
import re
import secrets
import socket
import time
import stat
from threading import BoundedSemaphore
from urllib.parse import parse_qs, quote, unquote, urlsplit

PATH = '/memory-visual-test-read'
ROOT = Path('/var/lib/assertion-memory-visual')
HEX = re.compile(r'[0-9a-f]{64}\Z')
ITEM = re.compile(r'(?:index\.html|assets/(?:graph\.worker-|index-)[A-Za-z0-9_-]+\.(?:js|css))\Z')
LIMIT = 2_400_000
BODY_LIMIT = 512
MIME = {'.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css'}


def digest(data):
    return sha256(data).hexdigest()


def read_small(path, limit):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags), 'rb') as file:
        if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
            raise ValueError('not a regular file')
        data = file.read(limit + 1)
        if len(data) > limit:
            raise ValueError('file exceeds bound')
        return data


def manifest(root, release):
    if not HEX.fullmatch(release):
        raise ValueError('invalid release')
    directory = root / 'releases' / release
    if directory.is_symlink() or (directory / 'assets').is_symlink():
        raise ValueError('invalid release path')
    body = read_small(directory / 'manifest.json', 1024)
    if digest(body) != release:
        raise ValueError('manifest changed')
    parsed = json.loads(body)
    if (not isinstance(parsed, dict) or len(parsed) != 4 or 'index.html' not in parsed
            or any(not ITEM.fullmatch(k) or not isinstance(v, str) or not HEX.fullmatch(v)
                   for k, v in parsed.items())):
        raise ValueError('invalid manifest')
    return directory, parsed

ENTRY_ASSET = re.compile(rb'((?:src|href)=")\./(assets/index-[A-Za-z0-9_-]+\.(?:js|css))(")')


def standalone_entry_html(html, release, files):
    """Resolve built asset references without moving the browser off /visual."""
    prefix = b'/visual/' + release.encode('ascii') + b'/'
    seen = set()

    def qualify(match):
        asset = match[2].decode('ascii')
        if asset not in files or asset in seen:
            raise ValueError('Invalid standalone entry asset')
        seen.add(asset)
        return match[1] + prefix + match[2] + match[3]

    result = ENTRY_ASSET.sub(qualify, html)
    expected = {name for name in files if name.startswith('assets/index-')}
    if seen != expected or {Path(name).suffix for name in seen} != {'.js', '.css'}:
        raise ValueError('Incomplete standalone entry assets')
    return result


def current_release(root):
    """Read the shared journal receiver's atomic pointer, without following it."""
    target = Path(os.readlink(root / 'current'))
    if target.parent not in (Path('releases'), root.absolute() / 'releases'):
        raise ValueError('current escaped this visual environment')
    key = target.name
    if not HEX.fullmatch(key):
        raise ValueError('invalid visual release identity')
    return key


QUEUE_LIMIT = 2_400_000 # up to 50 cards, each with 128 bounded member identifiers
BASE_ORIGIN = re.compile(r'http://127\.0\.0\.1:([1-9][0-9]{0,4})\Z')
SNAPSHOT_KEYS = {'stage', 'release_version', 'release_generation', 'global_order',
                 'snapshot_at', 'queues', 'processing_control'}


def unique_json(body):
    def unique(pairs):
        result = {}
        for k, v in pairs:
            if k in result:
                raise ValueError('duplicate field')
            result[k] = v
        return result
    def reject_constant(_):
        raise ValueError('non-JSON value')
    return json.loads(body.decode('utf-8'), object_pairs_hook=unique, parse_constant=reject_constant)



def snapshot_queues(queues, limit, offset, *, batch_remove=False):
    if not isinstance(queues, list) or len(queues) > 16:
        return False
    ids = set()
    for q in queues:
        if (not isinstance(q, dict) or set(q) - {'source_count'} != {'id','status','ordering','total','next_offset','items'}
                or ('source_count' in q and (q['id']!='source' or type(q['source_count']) is not int or q['source_count']<q['total']))
                or any(not isinstance(q[k], str) or not re.fullmatch(r'[a-z][a-z0-9_]{0,63}',q[k])
                       for k in ('id','status','ordering'))
                or q['id'] in ids or type(q['total']) is not int or q['total'] < 0
                or type(q['next_offset']) not in (int, type(None))
                or q['next_offset'] != (offset+limit if offset+limit < q['total'] else None)
                or not isinstance(q['items'], list)
                or len(q['items']) != max(0, min(limit,q['total']-offset))):
            return False
        ids.add(q['id'])
        for row in q['items']:
            if (not isinstance(row, dict) or set(row) - {'hold_reason','session_id','remove_revision','preview_revision','members','member_count'} != {'id','status','phase','position','available_at'}
                    or (row.get('remove_revision') is not None and (q['id'] not in ('source','maintenance') or type(row['remove_revision']) is not str or not REVISION.fullmatch(row['remove_revision'])))
                    or (row.get('preview_revision') is not None and (q['id']!='source' or type(row['preview_revision']) is not str or not REVISION.fullmatch(row['preview_revision'])))
                    or row.get('hold_reason') not in (None,'global_pause','session_excluded','incomplete_source')
                    or (row.get('session_id') is not None and not session_identifier(row['session_id']))
                    or not isinstance(row['id'], str) or not 1 <= len(row['id']) <= 512
                    or any(not isinstance(row[k], str) or not re.fullmatch(r'[a-z][a-z0-9_]{0,63}',row[k])
                           for k in ('status','phase'))
                    or (row['position'] is not None and (type(row['position']) is not int or row['position'] < 1))
                    or (row['available_at'] is not None and
                        (not isinstance(row['available_at'], str) or len(row['available_at']) > 64))):
                return False
            if 'members' in row or 'member_count' in row:
                members=row.get('members')
                if (q['id']!='source' or 'source_count' not in q
                        or not re.fullmatch(r'batch:[a-f0-9]{64}',row['id'])
                        or 'preview_revision' in row
                        or ('remove_revision' in row and (not batch_remove or row['status'] not in ('ready','paused')
                            or row['phase']!='extract' or type(row['remove_revision']) is not str
                            or not REVISION.fullmatch(row['remove_revision'])))
                        or type(row.get('member_count')) is not int or type(members) is not list
                        or not 1<=len(members)==row['member_count']<=128):
                    return False
                member_ids=set()
                for member in members:
                    if (type(member) is not dict or set(member)-{'preview_revision'}!={'id'}
                            or not removal_identity({'queue_id':'source','item_id':member['id']})
                            or member['id'] in member_ids
                            or ('preview_revision' in member and (type(member['preview_revision']) is not str
                                or not REVISION.fullmatch(member['preview_revision'])))):
                        return False
                    member_ids.add(member['id'])
    return True


def queue_client(origin, key, *, stage='test', disclose_pause=False, graph_ready=None):
    address = BASE_ORIGIN.fullmatch(origin)
    if stage not in ('test','prod') or not address or int(address[1]) > 65535 or not HEX.fullmatch(key):
        raise ValueError('invalid local TEST Base settings')
    def fetch(limit, offset):
        if (type(limit) is not int or not 1 <= limit <= 50 or
                type(offset) is not int or not 0 <= offset <= 1_000_000):
            raise ValueError('invalid page')
        http = HTTPConnection('127.0.0.1', int(address[1]), timeout=3)
        try:
            http.request('GET', f'/api/v1/queue-status?limit={limit}&offset={offset}',
                         headers={'Authorization': 'Bearer '+key, 'Accept': 'application/json',
                                  'Connection': 'close',
                                  **({'X-Memory-Queue-Format':'batch-cards-v1','X-Memory-Queue-Batch-Remove':'atomic-v1','X-Memory-Queue-Reset-V2':'binding-v2'} if disclose_pause else {})})
            response = http.getresponse()
            if (response.status != 200 or response.headers.get_content_type() != 'application/json'
                    or response.headers.get('Content-Encoding') is not None):
                raise ValueError('Base queue unavailable')
            raw = response.read(QUEUE_LIMIT+1)
            if len(raw) > QUEUE_LIMIT:
                raise ValueError('Base queue page too large')
            value = unique_json(raw)
            ctl = value.get('processing_control') if isinstance(value, dict) else None
            if (not isinstance(value, dict) or set(value)-{'database_clear'} != SNAPSHOT_KEYS or value['stage'] != stage
                    or not isinstance(value['release_version'], str)
                    or not re.fullmatch(r'assertion-memory-v[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]+)?', value['release_version'])
                    or not isinstance(value['release_generation'], str) or not HEX.fullmatch(value['release_generation'])
                    or not isinstance(value['snapshot_at'], str) or len(value['snapshot_at']) > 64
                    or value['global_order'] is not False or not snapshot_queues(value['queues'],limit,offset,batch_remove=disclose_pause)
                    or not isinstance(ctl, dict) or set(ctl) != {'paused', 'revision', 'can_change'}
                    or type(ctl['paused']) is not bool or type(ctl['can_change']) is not bool
                    or not isinstance(ctl['revision'], str) or not re.fullmatch(r'[0-9a-f]{32}',ctl['revision'])):
                raise ValueError('invalid TEST Base queue page')
            item = value.pop('database_clear',None)
            if disclose_pause and isinstance(item,dict) and callable(graph_ready):
                try:
                    clear_state({'stage':stage,**item},stage)
                except ValueError:
                    pass
                else:
                    if item['can_clear'] and graph_ready(item['scope']):
                        value['database_clear']={k:item[k] for k in ('revision','can_clear','capture_rearm')}
            capabilities={'live':False}
            if disclose_pause and ctl['can_change']:
                capabilities['standalone_pause']=True
            if disclose_pause and ctl['can_change']:
                capabilities['standalone_queue_sessions']=True
            if not disclose_pause:
                for q in value['queues']:
                    for row in q['items']:
                        row.pop('session_id',None)
                        # TEST legacy dashboard carries opaque optimistic-revision hints only.
                        # Exact owner controls separately gate any read of text or state change.
                        if stage!='test':
                            for k in ('remove_revision','preview_revision'): row.pop(k,None)
            # Local Base readiness never grants direct browser writes or a
            # mutation capability on the legacy Sites transport.
            ctl['can_change']=False
            return json.dumps({**value, 'capabilities': capabilities, 'readiness': []},
                              allow_nan=False, separators=(',', ':')).encode('utf-8')
        finally:
            http.close()
    return fetch


STANDALONE_HOST = re.compile(r'https://([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+)\Z')
GRAPH_RE = re.compile(r'/api/v1/(?:capabilities|graph|search|events|bookmarks|'
    r'graph/[A-Za-z0-9:_-]+/(?:nodes\.bin|edges\.bin|topics|sessions|nodes/[0-9]+(?:/edges)?|edges/[0-9]+)|'
    r'(?:nodes|edges|sources|overviews)/[A-Za-z0-9:/_@.-]+)\Z')
GRAPH_LIMIT = 32_000_000
STANDALONE_AUTH = 'X-Memory-Visual-Owner-Ingress'
PAUSE_OWNER_AUTH = 'X-Memory-Visual-Pause-Owner-Ingress'


def standalone_config(origin, ingress, graph_origin, graph_key):
    parsed=STANDALONE_HOST.fullmatch(origin)
    graph=BASE_ORIGIN.fullmatch(graph_origin)
    if (not parsed or len(parsed[1])>253 or not HEX.fullmatch(ingress)
            or not graph or int(graph[1])>65535 or not HEX.fullmatch(graph_key)
            or ingress==graph_key):
        raise ValueError('Invalid standalone Visual owner boundary')
    return (origin,parsed[1],ingress,int(graph[1]),graph_key)


def path_and_query(raw):
    if (not raw.startswith('/') or raw.startswith('//') or '#' in raw or '\\' in raw or len(raw)>3000
            or any(ord(c)<=32 or ord(c)>126 for c in raw)):
        raise ValueError('Invalid standalone request path')
    parsed=urlsplit(raw)
    if re.search(r'%(?:2f|5c)',parsed.path,re.I):
        raise ValueError('Ambiguous standalone request path')
    path=unquote(parsed.path,errors='strict')
    if any(x in ('.','..') for x in path.split('/')) or '%' in path or '\\' in path:
        raise ValueError('Invalid standalone request path')
    return path,parsed.query


BROWSER_PAUSE = '/api/v1/processing/pause'
BASE_PAUSE = '/api/v1/queue-pause'
REVISION = re.compile(r'[0-9a-f]{32}\Z')


BROWSER_SESSIONS = '/api/v1/processing/sessions'
BASE_SESSIONS = '/api/v1/queue-sessions'
BASE_POLICY = '/api/v1/queue-processing-policy'
BASE_PARALLELISM = '/api/v1/queue-parallelism'
LIMIT_MAXIMUMS = dict.fromkeys(('questions', 'utterances', 'links'), 50)
LEGACY_LIMIT_MAXIMUMS = {'questions': 8, 'utterances': 4, 'links': 4}
BROWSER_REMOVE = '/api/v1/processing/items/remove'
BASE_REMOVE = '/api/v1/queue-items/remove'
BROWSER_CLEAR = '/api/v1/processing/database/clear-v2'
BASE_CLEAR = '/api/v1/queue-database/clear'
BROWSER_PREVIEW = '/api/v1/processing/items/source-preview'
BASE_PREVIEW = '/api/v1/queue-items/source-preview'


REARM_STATES=frozenset(('not_cleared','unknown','not_required','waiting','confirmed'))

def clear_state(value, stage):
    if (type(value) is not dict or set(value)!={'stage','revision','can_clear','scope','capture_rearm'}
            or value['stage']!=stage or type(value['capture_rearm']) is not str or value['capture_rearm'] not in REARM_STATES or type(value['can_clear']) is not bool or type(value['scope']) is not str or not HEX.fullmatch(value['scope'])
            or type(value['revision']) is not str or not REVISION.fullmatch(value['revision'])):
        raise ValueError('invalid Base database clear state')
    return value


def clear_receipt(value, stage):
    if (type(value) is not dict or set(value)!={'stage','revision','cleared','capture_rearm'}
            or value['stage']!=stage or value['cleared'] is not True or value['capture_rearm'] not in ('waiting','not_required')
            or type(value['revision']) is not str or not REVISION.fullmatch(value['revision'])):
        raise ValueError('invalid Base database clear receipt')
    return value


def preview_receipt(value, stage):
    if (type(value) is not dict or set(value)!={'stage','queue_id','item_id','source_preview','source_role'}
            or value['stage']!=stage or value['queue_id']!='source' or not removal_identity(value)
            or type(value['source_preview']) is not str or not 0<len(value['source_preview'])<=240
            or value['source_role'] not in (None,'user','assistant','system','developer','tool')):
        raise ValueError('invalid Base source preview')
    return value



def removal_identity(value):
    return (value.get('queue_id') in ('source','maintenance') and type(value.get('item_id')) is str
            and 0<len(value['item_id'])<=512 and not any(ord(c)<32 or ord(c)==127 or 0xD800<=ord(c)<=0xDFFF for c in value['item_id']))


def removal_receipt(value, stage):
    if (type(valu