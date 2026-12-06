"""Graph -> existing Base PROD owner REST. No user-selected routes or authorities."""
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import stat
import time

from prototypes.assertion_memory import processing_control
from prototypes.assertion_memory.database_clear import PATH as CLEAR, REARM_STATES, RESET_HEADER, RESET_FORMAT
from prototypes.assertion_memory.queue_item_removal import PATH as REMOVE, PREVIEW_PATH
from prototypes.assertion_memory.queue_pause_proof import ENVELOPE, HEX, PATH as PAUSE, TTL, ProvenOwner, canonical
from prototypes.assertion_memory.queue_pause_rest import unique
from prototypes.assertion_memory.queue_processing_policy import PATH as POLICY
from prototypes.assertion_memory.queue_parallelism import PATH as PARALLELISM, MAXIMUMS, validate_limits
from prototypes.assertion_memory.queue_session_control import PATH as SESSIONS

from .common import APIError
from prototypes.assertion_memory.graph_node_removal import PATH as GRAPH_REMOVE, PREVIEW_PATH as GRAPH_PREVIEW

_NODE_CONFLICTS={'dependency_proof_unavailable','dependent_thoughts','thought_work_in_progress',
                 'thought_changed_or_missing','thought_not_current_graph_node','node_confirmation_stale','graph_change_unconfirmed'}


_ROUTES = {
    'clear_prepare': ('GET', CLEAR, frozenset()),
    'clear_commit': ('PUT', CLEAR, frozenset()),
    'pause_prepare': ('GET', PAUSE, frozenset()),
    'pause_set': ('PUT', PAUSE, frozenset(('paused',))),
    'sessions_prepare': ('GET', SESSIONS, frozenset()),
    'sessions_set': ('PUT', SESSIONS, frozenset(('selected_session_ids',))),
    'policy_prepare': ('GET', POLICY, frozenset()),
    'policy_set': ('PUT', POLICY, frozenset(('policy',))),
    'parallelism_prepare': ('GET', PARALLELISM, frozenset()),
    'parallelism_set': ('PUT', PARALLELISM, frozenset(('limits',))),
    'item_preview': ('PUT', PREVIEW_PATH, frozenset(('queue_id', 'item_id'))),
    'item_remove': ('PUT', REMOVE, frozenset(('queue_id', 'item_id'))),
}
_CREDENTIALS = ('queue-base-token', 'pause-read-token', 'pause-write-token', 'pause-owner-digest', 'pause-proof-key')
_SNAPSHOT_FIELDS = {'stage', 'release_version', 'release_generation', 'global_order',
                    'snapshot_at', 'queues', 'processing_control'}
_RELEASE = re.compile(r'assertion-memory-v[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]+)?\Z')


class ProdOwnerBridge:
    stage = 'prod'
    port = 8903
    def __init__(self, queue_key, read_key, write_key, owner_digest, proof_key, *,
                 http_connection=HTTPConnection, clock=time.time):
        keys=(queue_key,read_key,write_key,owner_digest)
        if (any(type(k) is not str or not HEX.fullmatch(k) for k in keys)
                or type(proof_key) is not bytes or len(proof_key)!=32 or len(set((*keys,proof_key.hex())))!=5):
            raise ValueError('Invalid existing PROD Base authority')
        self._queue,self._read,self._write,self._owner=keys
        self._secret,self._connection,self._clock=proof_key,http_connection,clock

    def _request(self, method, path, token, *, body=None, proof=None, limit=64_000, timeout=4):
        headers={'Accept':'application/json','Authorization':'Bearer '+token,'Connection':'close'}
        if path == CLEAR:
            headers[RESET_HEADER.decode('ascii')]=RESET_FORMAT.decode('ascii')
        if body is not None:
            signed=hmac.new(self._secret,canonical(body,proof),sha256).hexdigest()
            headers.update(dict(zip((h.decode('ascii') for h in ENVELOPE),
                (proof.owner,str(proof.issued_at),str(proof.expires_at),proof.nonce,signed))))
            headers['Content-Type']='application/json'
        if path.startswith('/api/v1/queue-status?'):
            headers['X-Memory-Queue-Format']='batch-cards-v1'
        conn=None
        try:
            conn=self._connection('127.0.0.1',self.port,timeout=timeout)
            conn.request(method,path,body=body,headers=headers)
            rsp=conn.getresponse()
            if rsp.status==409 and path in (GRAPH_REMOVE,GRAPH_PREVIEW) and rsp.headers.get_content_type()=='application/json':
                raw=rsp.read(1025)
                value=json.loads(raw,object_pairs_hook=unique) if len(raw)<=1024 else {}
                code=value.get('error') if type(value) is dict else None
                if code in _NODE_CONFLICTS:
                    from prototypes.assertion_memory.graph_node_removal import NodeConflict
                    raise NodeConflict(code)
            if rsp.status==409:
                raise processing_control.Conflict('Base owner state changed')
            if (rsp.status!=200 or rsp.headers.get_content_type()!='application/json'
                    or rsp.headers.get('Content-Encoding') is not None):
                raise APIError('queue_unavailable','Base owner service unavailable',503)
            raw=rsp.read(limit+1)
            if len(raw)>limit:
                raise ValueError()
            result=json.loads(raw,object_pairs_hook=unique)
            if type(result) is not dict or result.get('stage')!=self.stage:
                raise ValueError()
            return result
        except (OSError, HTTPException, ValueError) as error:
            if isinstance(error,processing_control.Conflict):
                raise
            raise APIError('queue_unavailable','Invalid or unavailable Base owner response',503) from None
        finally:
            if conn is not None:
                conn.close()

    def perform(self, action, args):
        if action not in _ROUTES or type(args) is not dict:
            raise ValueError('Unsupported Base owner action')
        method,path,fields=_ROUTES[action]
        if method=='GET':
            if args:
                raise ValueError('Unexpected Base read arguments')
            return self._check_state(path,self._request(method,path,self._read),args)
        revision=args.get('expected_revision')
        if (set(args)!=fields|{'expected_revision'} or type(revision) is not str
                or not processing_control.REVISION.fullmatch(revision)):
            raise ValueError('Invalid Base owner body')
        body=json.dumps(args,separators=(',',':'),ensure_ascii=True).encode('ascii')
        if len(body)>(16384 if path in (SESSIONS,POLICY) else 1024):
            raise ValueError('Oversized Base owner body')
        now=int(self._clock())
        proof=ProvenOwner(self._owner,revision,now,now+TTL,secrets.token_hex(16),'prod',path)
        return self._check_state(path,self._request(method,path,self._write,body=body,proof=proof,timeout=17 if path==CLEAR else 4),args)

    @staticmethod
    def _check_state(path, value, args):
        if path==CLEAR:
            read=not args
            expected=({'stage','revision','can_clear','scope','capture_rearm'} if read else
                      {'stage','revision','cleared','capture_rearm'})
            if (set(value)!=expected or not isinstance(value['revision'],str)
                    or not processing_control.REVISION.fullmatch(value['revision'])
                    or not isinstance(value['capture_rearm'],str) or value['capture_rearm'] not in REARM_STATES
                    or (read and (type(value['can_clear']) is not bool
                                  or type(value['scope']) is not str or not HEX.fullmatch(value['scope'])))
                    or (not read and value['cleared'] is not True)):
                raise APIError('queue_unavailable','Invalid private clear response',503)
            return value
        expected={
            PAUSE:{'stage','revision','paused'},
            SESSIONS:{'stage','revision','selected_session_ids','sessions'},
            POLICY:{'stage','revision','policy','sessions'},
            PARALLELISM:{'stage','revision','limits','maximums'},
            PREVIEW_PATH:{'stage','queue_id','item_id','source_preview','source_role'},
            REMOVE:{'stage','queue_id','item_id','removed','effect'},
        }[path]
        if (set(value)!=expected
                or (path in (PAUSE,SESSIONS,POLICY,PARALLELISM) and (type(value['revision']) is not str
                    or not processing_control.REVISION.fullmatch(value['revision'])))
                or (path==PAUSE and type(value['paused']) is not bool)
                or (path in (SESSIONS,POLICY) and type(value['sessions']) is not list)
                or (path in (REMOVE,PREVIEW_PATH) and (value['item_id']!=args['item_id']
                    or value['queue_id']!=args['queue_id']))
                or (path==REMOVE and (value['removed'] is not True
                    or value['effect']!=('source_and_queue' if args['queue_id']=='source' else 'queue_only')))
                or (path==PREVIEW_PATH and (type(value['source_preview']) is not str
                    or not 0<len(value['source_preview'])<=240
                    or value['source_role'] not in (None,'user','assistant','system','developer','tool')))):
            raise APIError('queue_unavailable','Invalid Base owner receipt',503)
        if path==PARALLELISM:
            try:
                validate_limits(value['limits'])
            except ValueError as error:
                raise APIError('queue_unavailable','Invalid queue limits',503) from error
            if value['maximums']!=MAXIMUMS:
                raise APIError('queue_unavailable','Invalid queue maximums',503)
        return value

    def queue_snapshot(self, *, limit, offset):
        if type(limit) is not int or not 1<=limit<=50 or type(offset) is not int or not 0<=offset<=1_000_000:
            raise ValueError('Invalid Base queue page')
        value=self._request('GET',f'/api/v1/queue-status?limit={limit}&offset={offset}',self._queue,
                            timeout=3,limit=2_400_000)
        control=value.get('processing_control')
        if (set(value)!=_SNAPSHOT_FIELDS or value.get('global_order') is not False
                or not isinstance(value.get('release_version'),str) or not _RELEASE.fullmatch(value['release_version'])
                or not isinstance(value.get('release_generation'),str) or not HEX.fullmatch(value['release_generation'])
                or not isinstance(value.get('snapshot_at'),str) or len(value['snapshot_at'])>64
                or not isinstance(value.get('queues'),list) or len(value['queues'])>3
                or not isinstance(control,dict) or set(control)!={'paused','revision','can_change'}
                or type(control['paused']) is not bool or type(control['can_change']) is not bool
                or type(control['revision']) is not str or not processing_control.REVISION.fullmatch(control['revision'])):
            raise APIError('queue_unavailable','Invalid Base queue projection',503)
        return value


class GraphNodeOwnerBridge(ProdOwnerBridge):
    """Same pinned private request envelope in both lanes; no public authority."""
    def __init__(self, queue_key, read_key, write_key, owner_digest, proof_key, *, stage, **kwargs):
        if stage not in ('test','prod'):
            raise ValueError('An explicit Graph-to-Base lane is required')
        super().__init__(queue_key,read_key,write_key,owner_digest,proof_key,**kwargs)
        self.stage,self.port=stage,8893 if stage=='test' else 8903

    def perform(self, action, args):
        from prototypes.assertion_memory.graph_node_removal import check_request
        paths={'graph_node_preview':GRAPH_PREVIEW,'graph_node_remove':GRAPH_REMOVE}
        if (action not in paths or type(args) is not dict
                or set(args)!={'thought_id','thought_version','expected_revision'}):
            raise ValueError('Unsupported private graph action')
        check_request(args['thought_id'],args['thought_version'])
        revision=args['expected_revision']
        if (type(revision) is not str or not processing_control.REVISION.fullmatch(revision)
                or action=='graph_node_preview' and revision!='0'*32):
            raise ValueError('Invalid node confirmation')
        path=paths[action]
        body=json.dumps(args,separators=(',',':'),ensure_ascii=True).encode('ascii')
        now=int(self._clock())
        proof=ProvenOwner(self._owner,revision,now,now+TTL,secrets.token_hex(16),self.stage,path)
        value=self._request('PUT',path,self._write,body=body,proof=proof,limit=2048,timeout=8)
        expected={'stage','thought_id','thought_version','revision','scope','source_revision'}
        if action=='graph_node_remove':
            expected.add('removed')
        if (set(value)!=expected or value['thought_id']!=args['thought_id'] or value['thought_version']!=args['thought_version']
                or type(value['revision']) is not str or not processing_control.REVISION.fullmatch(value['revision'])
                or any(type(value[k]) is not str or not HEX.fullmatch(value[k]) for k in ('scope','source_revision'))
                or action=='graph_node_remove' and (value['removed'] is not True or value['revision']!=revision)):
            raise APIError('queue_unavailable','Invalid Base graph node receipt',503)
        return value


def _read_owner_credentials(credentials_directory):
    if not isinstance(credentials_directory,(str,Path)) or not Path(credentials_directory).is_absolute():
        raise ValueError('PROD Base owner bridge requires existing systemd credentials')
    root=Path(credentials_directory)
    if root.resolve(strict=True)!=root or not root.is_dir():
        raise ValueError('Invalid systemd credentials directory')
    directory=os.open(root,os.O_RDONLY|os.O_NOFOLLOW|os.O_DIRECTORY|os.O_CLOEXEC)
    try:
        dirmeta=os.fstat(directory)
        if (dirmeta.st_uid not in (0,os.geteuid()) or dirmeta.st_mode&0o022
                or not os.path.samestat(dirmeta,root.lstat())):
            raise ValueError('Invalid systemd credentials directory')
        def read(name):
            fd=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC,dir_fd=directory)
            try:
                meta=os.fstat(fd)
                if (not stat.S_ISREG(meta.st_mode) or meta.st_uid not in (0,os.geteuid())
                        or meta.st_mode&0o077 or meta.st_nlink!=1 or meta.st_size not in (64,65)):
                    raise ValueError('Invalid existing systemd credential')
                raw=os.read(fd,66)
                value=raw.removesuffix(b'\n').decode('ascii')
                if not HEX.fullmatch(value):
                    raise ValueError('Invalid existing systemd credential')
                return value
            finally:
                os.close(fd)
        return tuple(map(read,_CREDENTIALS))
    finally:
        os.close(directory)


def configured_prod_owner_bridge(credentials_directory):
    queue,read_key,write_key,owner,secret=_read_owner_credentials(credentials_directory)
    return ProdOwnerBridge(queue,read_key,write_key,owner,bytes.fromhex(secret))
