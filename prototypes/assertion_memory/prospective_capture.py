"""Private, uncommitted material for exposed sequential capture revisions."""
from contextlib import contextmanager
from dataclasses import asdict,dataclass
from datetime import datetime,timezone
from hashlib import sha256
from .model import ModelError
from .queue import LeaseLost
from .thought_store import (ThoughtStore, ThoughtConflict,_finalize_publication,_object,_publication_material,
                            _require_prospective_material)


@dataclass(frozen=True)
class PendingPrior:
    event: object
    claim: object
    order: tuple
    material: object
    digest: str
    plan: object
    owner: object
    owner_receipt: tuple | None
    new_lineage: bool=False


class _PreviewStore:
    """Only existing-head read and canonical material preview are available."""
    def __init__(self,store,expected,*,created_id=None,overlay=None):
        self.canonical,self.expected=store,expected
        self.created_id,self.overlay=created_id,overlay
        self.effect=None

    def get(self,identity,version=None):
        if self.overlay is not None and identity==self.overlay.id and version in (None,self.overlay.version):
            return self.overlay
        return self.canonical.get(identity,version)

    def publish(self,text,question,origin,bases,metadata,thought_id,expected_version):
        if self.effect is not None:
            raise ThoughtConflict('prospective preview may publish exactly one plan')
        if self.expected is None:
            if thought_id is not None or expected_version is not None or self.created_id is None:
                raise ThoughtConflict('prospective create requires an unassigned canonical identity')
            thought_id=self.created_id
        elif thought_id!=self.expected.id or expected_version!=self.expected.version:
            raise ThoughtConflict('prospective capture only admits one exact existing head')
        with self.canonical.store.transaction() as db:
            live=self.get(thought_id)
            if live!=self.expected:
                raise ThoughtConflict('prospective capture target changed before preview')
            pinned=[ThoughtStore._pin_basis(self,db,basis) for basis in bases]
        material=_publication_material(text=text,question=question,origin=_object(origin,'origin'),
                                       metadata=_object(metadata,'metadata'),pinned=pinned)
        self.effect=_finalize_publication(live,thought_id=thought_id,material=material,
                                          created_at=datetime.now(timezone.utc).isoformat())
        return self.effect.proposed


class ProspectiveBatch:
    """Local, bounded per-dispatch read projection; not a durable replay flow."""
    def __init__(self,queue,canonical,batch_id,generation):
        self.queue,self.canonical,self.batch_id,self.generation=queue,canonical,batch_id,generation
        self.by_head={}
        self.by_event={}
        self.comparison_hints={}
        self.publishing=False
        self.published=set()

    def _order(self,db,event,claim,*,active=True):
        from .database_clear import revision
        if revision(db)!=self.generation or self.queue.get_event(event.id)!=event:
            raise LeaseLost('prospective capture generation or source changed')
        if claim.job.event_id!=event.id:
            raise LeaseLost('prospective capture claim does not own source')
        row=db.execute("""SELECT m.ordinal,p.position,e.rowid FROM memory_capture_batch_members m
            JOIN memory_capture_batches b USING(batch_id) JOIN memory_raw_events e ON e.id=m.event_id
            LEFT JOIN memory_event_positions p ON p.event_id=e.id
            WHERE b.batch_id=? AND b.state='dispatching' AND b.session_id=? AND m.event_id=?""",
            (self.batch_id,event.session_id,event.id)).fetchone()
        if row is None:
            raise LeaseLost('prospective capture member left the batch')
        if active:
            from .native_assertion_check import _assert_repeat_lease
            _assert_repeat_lease(db,self.queue,claim)
        return tuple(row)

    def _owner_receipt(self,db,owner):
        if self.queue.get_event(owner.id)!=owner:
            raise ThoughtConflict('prospective prior owner source changed')
        batch=owner.metadata.get('capture_batch_id')
        if batch is None:
            return None
        rows=db.execute("""SELECT m.ordinal,r.delivery_seq,r.stream_id
            FROM memory_capture_batch_members m JOIN memory_capture_batches b USING(batch_id)
            JOIN memory_ingest_receipts r USING(event_id)
            JOIN memory_ingest_streams s ON s.stream_id=r.stream_id
            WHERE m.batch_id=? AND m.event_id=? AND b.state='completed'
              AND b.session_id=? AND s.session_id=? AND b.stream_id=s.stream_id""",
              (batch,owner.id,owner.session_id,owner.session_id)).fetchall()
        if len(rows)!=1:
            raise ThoughtConflict('prospective prior native receipt changed')
        return tuple(rows[0])

    def _owner(self,event,plan,selection):
        from .thought_engine import ThoughtEngine
        origin=plan.target.origin
        owner_id=origin.get('event_id')
        owner=self.queue.get_event(owner_id) if isinstance(owner_id,str) else None
        if (owner is None or origin!=plan.origin or origin.get('kind')!='source_interpretation'
                or not selection.permits_capture_event(owner.id) or owner.id==event.id
                or owner.scope!=event.scope or owner.session_id!=event.session_id
                or origin.get('session_id')!=owner.session_id
                or ('scope' in origin and origin['scope']!=owner.scope)):
            raise ThoughtConflict('prospective prior is outside the original capture scope')
        stock=ThoughtEngine._raw_origin(asdict(owner))
        stock.update(kind='source_interpretation',event_id=owner.id,scope=owner.scope)
        if any(key not in stock or stock[key]!=value for key,value in origin.items()):
            raise ThoughtConflict('prospective prior origin does not match its raw source')
        return owner

    def _local_receipt(self,db,event):
        rows=db.execute("""SELECT m.ordinal,r.delivery_seq,r.stream_id
            FROM memory_capture_batch_members m JOIN memory_capture_batches b USING(batch_id)
            JOIN memory_ingest_receipts r ON r.event_id=m.event_id AND r.stream_id=b.stream_id
            JOIN memory_ingest_streams s ON s.stream_id=r.stream_id
            WHERE m.batch_id=? AND m.event_id=? AND b.state='dispatching'
              AND b.session_id=? AND s.session_id=?""",
              (self.batch_id,event.id,event.session_id,event.session_id)).fetchall()
        if len(rows)!=1 or self.queue.get_event(event.id)!=event:
            raise LeaseLost('prospective current receipt changed')
        return tuple(rows[0])

    def _receipt_matches(self,db,item):
        reader=self._local_receipt if item.new_lineage else self._owner_receipt
        return reader(db,item.owner)==item.owner_receipt

    def _initial_head(self,item):
        return None if item.new_lineage else item.material.old

    def is_local_creation(self,prior,selection):
        scoped=getattr(selection,'_prospective',None)
        item=None if scoped is None or scoped[0] is not self else scoped[1].get(prior.id)
        return (item is not None and item.new_lineage and item.material.old is None
                and item.material.proposed==prior)

    def stage_checked(self,event,claim,slot,*,needed):
        from .native_assertion_check import _CreateApproval,_UpdateApproval
        from .thought_publication import _one
        from .thought_engine import ThoughtEngine
        from types import SimpleNamespace
        if type(slot) is _CreateApproval and needed and slot.plan.target is None:
            if not any(type(hint) is tuple and hint[1][0]==event.id
                       for hint in self.comparison_hints.values()):
                return
            plan=slot.plan
            # Exact stock single, source-local, unlabeled, timeless admission.
            if len(plan.verified)!=1 or plan.question_origin is not None or plan.whole_refresh is not None:
                return
            draft,bases=plan.verified[0]
            if (draft.get('question') is not None or draft.get('event_time') is not None
                    or not bases or any(b.get('event_id')!=event.id for b in bases)
                    or plan.origin!=ThoughtEngine._source_packet(plan.research.engine,event)[2]):
                return
            identity='thought-'+sha256(f'native-create-v1:{self.generation}:{self.batch_id}:{event.id}'.encode()).hexdigest()
            with self.queue.store.transaction() as db:
                if self.canonical.get(identity,include_ineligible=True) is not None or self.canonical.resolve_alias(identity)!=identity:
                    raise ThoughtConflict('prospective creation identity is no longer absent')
                order,receipt=self._order(db,event,claim),self._local_receipt(db,event)
                preview=_PreviewStore(self.canonical,None,created_id=identity)
                _one(SimpleNamespace(thoughts=preview),draft,bases,plan.origin,None)
            item=PendingPrior(event,claim,order,preview.effect,preview.effect.digest,plan,event,receipt,True)
        elif type(slot) is _UpdateApproval and self.is_local_creation(slot.plan.target,slot.plan.research.selection):
            plan=slot.plan; previous=self.by_head.get(plan.target.id)
            if (previous is None or previous.material.old is not None or previous.material.proposed!=plan.target
                    or plan.origin!=previous.plan.origin or len(plan.verified)!=1):
                raise ThoughtConflict('prospective updater lost its original approved creation')
            draft,bases=plan.verified[0]
            with self.queue.store.transaction() as db:
                if (self.canonical.get(plan.target.id,include_ineligible=True) is not None
                        or not self._receipt_matches(db,previous)):
                    raise ThoughtConflict('prospective create/update lineage changed')
                order=self._order(db,event,claim)
                preview=_PreviewStore(self.canonical,plan.target,overlay=plan.target)
                _one(SimpleNamespace(thoughts=preview),draft,bases,plan.origin,plan.target)
            item=PendingPrior(event,claim,order,preview.effect,preview.effect.digest,plan,
                              previous.owner,previous.owner_receipt,True)
        elif type(slot) is _UpdateApproval:
            self.stage(event,claim,[slot.plan],needed=needed)
            return
        else:
            return
        self.by_head[item.material.proposed.id]=item
        self.by_event[event.id]=item

    def stage(self,event,claim,plans,*,needed):
        from .capture_question_research import PreparedProcessing
        from .thought_publication import _one
        from .thought_selection import ThoughtSelection
        from types import SimpleNamespace
        updates=[p for p in plans or () if type(p) is PreparedProcessing and p.target is not None]
        if not updates:
            return
        if any(p.target.id in self.by_head for p in updates):
            raise ModelError('second publication of one prospective prior is unsupported')
        if not needed:
            return
        plan=updates[0]
        if (len(updates)!=1 or len(plan.verified)!=1 or plan.whole_refresh is not None
                or plan.question_origin is not None or plan.answered_question is not None or plan.reused is not None
                or plan.target.id in self.by_head or event.id in self.by_event
                or self.queue.store._writing):
            raise ModelError('unsupported overlapping prospective capture updates')
        # Reapply the stock frozen selection admission and canonical pinning
        # without running a provider, a writer, or a publication observer.
        selection=ThoughtSelection(self.canonical,scope=event.scope,recorded_as_of=event.recorded_at,
            session_id=event.session_id,capture_bound=True,agent_bound=True,source_time=True)
        selection.capture_reads_closed=True
        if selection.get(plan.target.id)!=plan.target:
            raise ThoughtConflict('prospective capture target left the source selection')
        owner=self._owner(event,plan,selection)
        preview=_PreviewStore(self.canonical,plan.target)
        selection.thoughts=preview
        draft,bases=plan.verified[0]
        if any(basis.get('thought_id') in self.by_head for basis in bases):
            raise ModelError('prospective source update relies on an already staged head')
        with self.queue.store.transaction() as db:
            order=self._order(db,event,claim)
            owner_receipt=self._owner_receipt(db,owner)
            _one(SimpleNamespace(thoughts=selection),draft,bases,plan.origin,plan.target)
        if preview.effect is None:
            raise ModelError('prospective material could not be verified')
        item=PendingPrior(event,claim,order,preview.effect,preview.effect.digest,plan,owner,owner_receipt)
        self.by_head[plan.target.id]=item
        self.by_event[event.id]=item

    def apply(self, selection, event, claim, *, current_pins=(), admit_local_new=False):
        """Admit only provisionally revised earlier source events in this exact scope."""
        if not self.by_head:
            return
        with self.queue.store.transaction() as db:
            target_order,target_position,target_rowid=self._order(db,event,claim)
            eligible={}
            for identity,item in self.by_head.items():
                if item.new_lineage:
                    from .native_assertion_check import _raw_pin
                    hint=self.comparison_hints.get(event.id)
                    original=self.by_event.get(item.owner.id)
                    if (not admit_local_new or type(hint) is not tuple or hint[0] not in current_pins
                            or original is None or hint[1][0]!=item.owner.id
                            or hint[1] not in {_raw_pin(b) for b in original.material.proposed.bases}):
                        continue
                if item.event.scope!=event.scope or item.event.session_id!=event.session_id:
                    continue
                ordinal,position,rowid=self._order(db,item.event,item.claim)
                if ((ordinal,position,rowid)!=item.order
                        or not self._receipt_matches(db,item)):
                    raise LeaseLost('prospective source or original receipt changed')
                if ordinal>=target_order:
                    raise LeaseLost('prospective source is not a prior member')
                if not (rowid<target_rowid if target_position is None else
                        position is not None and position<target_position):
                    raise LeaseLost('prospective source is not strictly earlier')
                if (item.material.digest!=item.digest or not selection.permits_capture_event(item.event.id)
                        or selection.get(identity)!=self._initial_head(item)
                        or self.canonical.get(identity,include_ineligible=True)!=self._initial_head(item)):
                    raise ThoughtConflict('prospective prior left the exact source snapshot')
                prior=item.material.proposed
                key=(prior.id,prior.version)
                if item.new_lineage and item.material.old is not None:
                    old=item.material.old
                    selection._nodes[(old.id,old.version)]=old
                    selection._capture_versions.add((old.id,old.version))
                selection._nodes[key]=prior
                if not selection._eligible(prior,db,prospective_memo={}):
                    raise ThoughtConflict('prospective prior is outside the admitted scope')
                selection._selected[prior.id]=prior
                if item.new_lineage:
                    selection._observed_heads[prior.id]=prior.version
                selection._capture_versions.add(key)
                # Real v2 is not yet installed. No issued question proofs or
                # links belong to the prospective version.
                selection._question_proofs[key]=[]
                eligible[identity]=item
            selection._prospective=(self,eligible)

    def comparison_material(self,event,selection):
        from .native_assertion_check import _raw_pin,_checked_origin_witness
        hint=self.comparison_hints.get(event.id)
        current=getattr(selection,'_prospective',None)
        if type(hint) is not tuple or current is None:
            return {}
        result={}
        for identity,item in current[1].items():
            if not item.new_lineage or item.owner.id!=hint[1][0]:
                continue
            original=self.by_event[item.owner.id]
            pin=next((b for b in original.material.proposed.bases if _raw_pin(b)==hint[1]),None)
            if pin is not None:
                result[identity]={'event_id':pin['event_id'],'span':[pin['span']['start'],pin['span']['end']],
                    'text':pin['meaning'],'origin':_checked_origin_witness(
                        item.owner.actor,item.owner.source,item.owner.metadata)['visible']}
        return result

    def comparison_advisory(self,event,selection):
        hint=self.comparison_hints.get(event.id)
        if hint is None:
            return None
        current=getattr(selection,'_prospective',None)
        if hint=='source_comparison_unavailable' or current is None or not any(
                item.new_lineage for item in current[1].values()):
            return 'source_comparison_unavailable'
        return None

    def canonical_prior(self,identity,row,items):
        if identity not in items or row!=items[identity].material.proposed:
            return self.canonical.get(identity)==row
        item=items[identity]
        with self.queue.store.transaction() as db:
            if (item.material.digest!=item.digest
                    or self._order(db,item.event,item.claim,active=not self.publishing)!=item.order
                    or not self._receipt_matches(db,item)):
                return False
        return self.canonical.get(identity,include_ineligible=True)==(row if self.publishing else self._initial_head(item))

    def prewrite(self,db,checked_slots,claims):
        from .batch_failure_reason import tag_publication_drift
        from .native_assertion_check import _WindowRepeatSlot,current_research_catalog
        if not self.by_head:
            return
        for claim in claims:
            self.queue._assert_owned(db,claim)
        for item in self.by_event.values():
            if (item.material.digest!=item.digest or self._order(db,item.event,item.claim)!=item.order
                    or not self._receipt_matches(db,item)
                    or self.canonical.get(item.material.proposed.id,include_ineligible=True)!=self._initial_head(item)):
                raise tag_publication_drift(ThoughtConflict('prospective capture baseline drifted'),
                                            'snapshot_changed')
        for slot in checked_slots:
            if type(slot) is _WindowRepeatSlot:
                approval=slot.approval
                args=(approval._research,approval._envelope,approval._catalog)
            else:
                args=(slot.plan.research,slot.envelope,slot.catalog)
            incoming=getattr(args[0].selection,'_prospective',None)
            if incoming is not None and incoming[1] and not current_research_catalog(*args):
                raise tag_publication_drift(ThoughtConflict('prewrite prospective research snapshot drifted'),
                                            'snapshot_changed')
        self.publishing=True

    @contextmanager
    def writer(self,event_id,plan):
        item=self.by_event.get(event_id)
        if item is None or item.plan is not plan:
            yield
            return
        if not self.publishing or event_id in self.published:
            raise ThoughtConflict('prospective update publication is out of order')
        with _require_prospective_material(self.canonical,item.material):
            yield
        self.published.add(event_id)

    def assert_published(self,event_id):
        if event_id in self.by_event and event_id not in self.published:
            raise ThoughtConflict('prospective update did not reach publication')


def comparison_sidecar(value,catalog,events):
    """Decode exact comparison requests from the initial leased batch catalogue."""
    comparison={}
    order={raw.id:i for i,raw in enumerate(events)}
    warning='source_comparison_unavailable'
    def source(option):
        if type(option) is not int or not 0<=option<len(catalog.fragments):
            return None
        rows,bases=catalog.resolve([option])
        row,=rows;basis,=bases
        if row.get('role')!='source' or basis.get('event_id') not in order:
            return None
        if not basis.get('span') or not basis.get('meaning'):
            return None
        return basis
    if type(value) is not list or len(value)>len(events):
        return dict.fromkeys(order,warning)
    for entry in value:
        if type(entry) is not dict or set(entry)!={'target_fragment','earlier_fragment'}:
            return dict.fromkeys(order,warning)
        target=source(entry['target_fragment']); earlier=source(entry['earlier_fragment'])
        if target is None:
            return dict.fromkeys(order,warning)
        event_id=target['event_id']
        if earlier is None or order[earlier['event_id']]>=order[event_id] or event_id in comparison:
            comparison[event_id]=warning
        else:
            from .native_assertion_check import _raw_pin
            comparison[event_id]=(_raw_pin(target),_raw_pin(earlier))
    return comparison
