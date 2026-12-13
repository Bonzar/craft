"""One process, isolated SQLite/provider lanes, joined before supervisor unlock.

The caller owns the database flock and its heartbeat connection. Factories enter
inside each writing thread; neither engines, connections nor providers are shared.
A turn reserves the global attempt budget before it can claim durable work.
"""
from __future__ import annotations
from contextlib import ExitStack
from datetime import datetime,timedelta,timezone
import threading
import time
import logging
import errno
import sqlite3

from .queue_parallelism import DEFAULTS
from .storage import background_write_retry,is_sqlite_busy

_LOG=logging.getLogger(__name__)

_TABLES={'source':('memory_capture_jobs','id'),'derived':('memory_derived_work','scope'),
         'name':('memory_view_name_work','view_id'),'thought':('memory_thought_work','thought_id')}


class ActiveClaims:
    def __init__(self):
        self._lock=threading.Lock();self._claims=set()

    def observe(self,event,kind,identity,token):
        if kind not in _TABLES or event not in ('claimed','released'):
            raise ValueError('unknown processing claim observer event')
        if not isinstance(identity,str) or not isinstance(token,str) or not identity or not token:
            raise ValueError('typed claim identity/token required')
        with self._lock:
            key=(kind,identity,token)
            if event=='claimed':self._claims.add(key)
            else:self._claims.discard(key)

    def snapshot(self):
        with self._lock:return tuple(self._claims)

    def renew(self,db,*,lease_seconds=300,now=None):
        """Call only on the supervisor's connection/transaction. Never revive revoked/expired work."""
        instant=now or datetime.now(timezone.utc)
        current=instant.isoformat(timespec='microseconds')
        until=(instant+timedelta(seconds=lease_seconds)).isoformat(timespec='microseconds')
        count=0
        for kind,identity,token in self.snapshot():
            table,column=_TABLES[kind]
            count+=db.execute(f'UPDATE {table} SET lease_until=? WHERE {column}=? '
                "AND status='running' AND lease_token=? AND lease_until>?",(until,identity,token,current)).rowcount
        return count


class ProcessingPool:
    """Run bounded source and maintenance lanes until idle or a shared limit.

    worker_factory(lane, observer) is a context manager entered inside a lane.
    Workers implement run_once() and seconds_until_work(with_model=...). Each
    run_once claims at most one job and reports claimed/released token ownership.
    heartbeat runs only in the calling supervisor thread, also while draining.
    is_pausing stops new turns while admitted attempts retain write access.
    """
    def __init__(self,worker_factory,*,source_workers=DEFAULTS['utterances'],limit=0,idle_seconds=30,
                 poll_seconds=.1,heartbeat_seconds=30,heartbeat=None,claims=None,
                 write_retry_seconds=30,write_retry_poll_seconds=.05,is_pausing=None,
                 maintenance_workers=DEFAULTS['links'],lane_limits=None):
        if type(source_workers) is not int or source_workers<1:
            raise ValueError('source_workers outside admitted range')
        if maintenance_workers is not None and (type(maintenance_workers) is not int or maintenance_workers<1):
            raise ValueError('maintenance_workers outside admitted range')
        if type(limit) is not int or limit<0:raise ValueError('limit must be nonnegative')
        if min(idle_seconds,poll_seconds,heartbeat_seconds,write_retry_seconds,write_retry_poll_seconds)<=0:raise ValueError('positive pool intervals required')
        self.factory=worker_factory;self.source_workers=source_workers;self.limit=limit
        self.idle_seconds=idle_seconds;self.poll_seconds=poll_seconds;self.heartbeat_seconds=heartbeat_seconds
        self.heartbeat=heartbeat;self.claims=claims or ActiveClaims()
        self.is_pausing=is_pausing or (lambda: False)
        self.write_retry_seconds=write_retry_seconds;self.write_retry_poll_seconds=write_retry_poll_seconds
        self._condition=threading.Condition();self._construction=threading.Lock();self._stop=False
        self._completed=0;self._reserved=0;self._peak=0;self._errors=[]
        self._capacities={'source':source_workers}
        if maintenance_workers is not None:self._capacities['maintenance']=maintenance_workers
        self._lane_names={};self._next_index=0
        self._lane_reserved=dict.fromkeys(self._capacities,0)
        self._lane_limits=lane_limits
        self._idle={}
        self._last_work=time.monotonic();self._last_beat=0.0;self.threads=[]
        self._idle_stop=False
        self._heartbeat_busy=False;self._spawn_deferred=set()

    def _ceiling(self,lane):
        return self._capacities[lane] if self._lane_limits is None else self._lane_limits(lane)

    def _grow(self):
        # One watcher per lane, then only grow when the current cohort is
        # occupied. A large configured number is not an allocation request.
        self.threads[:]=[thread for thread in self.threads if thread.is_alive()]
        for lane in self._capacities:
            indices=[i for i,name in self._lane_names.items() if name==lane]
            if indices and (self._lane_reserved[lane]<len(indices)
                            or any(self._idle[i] for i in indices)):
                continue
            try:
                ceiling=self._ceiling(lane)
            except sqlite3.OperationalError as error:
                if not is_sqlite_busy(error):raise
                continue
            if len(indices)>=ceiling:continue
            index=self._next_index;self._next_index+=1
            self._lane_names[index]=lane;self._idle[index]=False
            thread=threading.Thread(target=self._lane,args=(index,lane),name=f'memory-{lane}-{index}',daemon=False)
            self.threads.append(thread)
            try:
                thread.start()
                self._spawn_deferred.discard(lane)
            except BaseException as error:
                self.threads.remove(thread);del self._lane_names[index];del self._idle[index]
                exhausted = ((isinstance(error, RuntimeError) and str(error) == "can't start new thread")
                             or (isinstance(error, OSError) and error.errno == errno.EAGAIN))
                if not exhausted:raise
                if lane not in self._spawn_deferred:
                    _LOG.warning('Processing worker spawn deferred: lane=%s host resources unavailable',lane)
                    self._spawn_deferred.add(lane)

    def _reserve(self,index):
        with self._condition:
            lane=self._lane_names[index]
            while not self._stop and not self.is_pausing():
                try:
                    ceiling=self._ceiling(lane)
                except sqlite3.OperationalError as error:
                    if not is_sqlite_busy(error):raise
                    # A transient lock cannot admit against an unknown limit.
                    self._idle[index]=False
                    self._condition.wait(self.poll_seconds)
                    continue
                if self._lane_reserved[lane]>=ceiling:
                    peers=[i for i,name in self._lane_names.items() if name==lane]
                    if len(peers)>ceiling and index!=min(peers):return False
                    self._idle[index]=True
                    self._condition.wait(self.poll_seconds)
                    continue
                if not self.limit or self._completed+self._reserved<self.limit:
                    self._lane_reserved[lane]+=1
                    self._reserved+=1;self._peak=max(self._peak,self._reserved)
                    self._idle[index]=False
                    return True
                if self._completed>=self.limit:return False
                self._condition.wait(self.poll_seconds)
            return False

    def _latch_idle_stop(self):
        # Called while holding _condition. A worker can observe all lanes idle
        # between supervisor samples. Once observed, don't admit another turn.
        if (not self._stop and self._reserved==0
                and set(self._lane_names.values())==self._capacities.keys()
                and all(self._idle.values()) and not self.claims.snapshot()
                and time.monotonic()-self._last_work>=self.idle_seconds):
            self._idle_stop=True
            self._stop=True
            self._condition.notify_all()
        return self._idle_stop

    def _finish(self,index,worked,deadline=None):
        with self._condition:
            self._reserved-=1
            self._lane_reserved[self._lane_names[index]]-=1
            self._idle[index]=not worked and deadline is None
            if worked:self._completed+=1;self._last_work=time.monotonic()
            if self.limit and self._completed>=self.limit:self._stop=True
            self._latch_idle_stop()
            self._condition.notify_all()

    def _open_worker(self,resources,index,lane):
        deadline=time.monotonic()+self.write_retry_seconds;has_warned=False
        while not self._stop:
            try:
                # A failed context entry unwinds the factory's partially created
                # resources. Only pre-yield construction is safe to restart.
                with self._construction:
                    if self._stop:return None
                    return resources.enter_context(self.factory(lane,self.claims.observe))
            except sqlite3.OperationalError as error:
                if not is_sqlite_busy(error):raise
                if self._stop:return None
                if time.monotonic()>=deadline:
                    _LOG.error('Processing constructor retry exhausted: lane=%s index=%s',lane,index)
                    raise
                if not has_warned:
                    _LOG.warning('Processing constructor deferred: lane=%s index=%s writer_busy',lane,index)
                    has_warned=True
                with self._condition:
                    if not self._stop:self._condition.wait(min(self.write_retry_poll_seconds,max(0,deadline-time.monotonic())))
        return None

    def _run_turn(self,index,worker):
        worked=False;deadline=0
        try:
            result=worker.run_once();worked=result is not None
            if not worked:deadline=worker.seconds_until_work(with_model=worker.model is not None)
        finally:self._finish(index,worked,deadline)
        if not worked:
            with self._condition:
                if not self._stop:self._condition.wait(self.poll_seconds)

    def _lane(self,index,lane):
        try:
            with background_write_retry(max_wait_seconds=self.write_retry_seconds,
                    poll_seconds=self.write_retry_poll_seconds),ExitStack() as resources:
                worker=self._open_worker(resources,index,lane)
                if worker is None:return
                while self._reserve(index):self._run_turn(index,worker)
        except BaseException as error:self._fail_lane(index,lane,error)
        finally:
            with self._condition:
                del self._lane_names[index];del self._idle[index]
                self._condition.notify_all()

    def _fail_lane(self,index,lane,error):
        _LOG.error('Processing lane failed: lane=%s index=%s error_type=%s',lane,index,type(error).__name__)
        with self._condition:
            self._errors.append(error);self._stop=True;self._condition.notify_all()

    def _beat(self):
        now=time.monotonic()
        if self.heartbeat is not None and now-self._last_beat>=self.heartbeat_seconds:
            try:self.heartbeat()
            except sqlite3.OperationalError as error:
                # A competing writer can outlast SQLite's busy timeout. Retry on
                # the next poll; renewal still cannot revive an expired lease.
                code=getattr(error,'sqlite_errorcode',None)
                if code is None or code & 0xff != sqlite3.SQLITE_BUSY:raise
                if not self._heartbeat_busy:
                    _LOG.warning('Processing heartbeat deferred: SQLite writer busy')
                self._heartbeat_busy=True
                return
            self._last_beat=now;self._heartbeat_busy=False

    def _stop_and_join(self):
        with self._condition:self._stop=True;self._condition.notify_all()
        failure=None
        while any(thread.is_alive() for thread in self.threads):
            try:
                self._beat()
                for thread in self.threads:thread.join(timeout=self.poll_seconds)
            except BaseException as error:
                # Even cancellation/heartbeat failure must not release flock while
                # a writing thread survives. Expired tokens are publication-fenced.
                if failure is None:failure=error
        return failure

    def run(self):
        if self.threads:raise RuntimeError('a processing pool epoch cannot be restarted')
        reason='idle';failure=None
        try:
            while True:
                self._beat()
                with self._condition:
                    if self._errors:break
                    if self.is_pausing():reason='paused';break
                    if self.limit and self._completed>=self.limit:reason='limit';break
                    if not self._stop:self._grow()
                    if self._latch_idle_stop():break
                    self._condition.wait(self.poll_seconds)
        except BaseException as error:
            _LOG.error('Processing supervisor failed: error_type=%s',type(error).__name__)
            failure=error
        finally:
            joined_failure=self._stop_and_join()
            failure=failure or joined_failure
        if failure is not None:raise failure
        if self._errors:raise self._errors[0]
        return {'reason':reason,'completed':self._completed,'source_workers':self.source_workers,
                'maintenance_workers':self._capacities.get('maintenance',0),'peak_reserved':self._peak}
