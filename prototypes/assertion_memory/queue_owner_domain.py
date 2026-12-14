"""Shared queue owner operations behind separately validated transports."""
from contextlib import closing, ExitStack
from datetime import datetime,timezone
from pathlib import Path
import sqlite3
import time

from . import queue_item_removal as items, queue_session_control as sessions
from .processing_control import Conflict
from .queue_rest import exact_database


def owner_operations(*, database, release_lease, identity, stage='test', fresh_only=False, baseline=None, correction_entitlement=None, correction_queue_selector=None):
    if stage not in ('test','prod') or fresh_only and stage!='prod':
        raise ValueError('Invalid queue owner scope')
    path=Path(database)
    expected=identity()

    def perform(action,args,authorize=None):
        if action in ('graph_node_remove','graph_node_correct','graph_node_signed_correct','graph_node_correction_prepare') and not callable(authorize):
            from .queue_pause_proof import ProofRejected
            raise ProofRejected()
        if action in ('batch_retry_prepare','batch_retry_commit') and (stage!='test' or not callable(authorize)):
            raise Conflict('Bound TEST owner authorization required')
        writing=action not in ('sessions_prepare','policy_prepare','clear_prepare','pause_prepare','parallelism_prepare','graph_node_preview','batch_retry_prepare','graph_node_correction_prepare')
        from . import database_clear
        with ExitStack() as leases:
            leases.enter_context(release_lease())
            if action in ('clear_commit','batch_retry_commit'):
                try:
                    leases.enter_context(database_clear.database_lease(path,exclusive=True))
                    leases.enter_context(database_clear.database_lease(path,exclusive=True,worker=True))
                except BlockingIOError:
                    raise Conflict('Database owner operation leases are busy') from None
            before=exact_database(path)
            if identity()!=expected:
                raise Conflict('Deployment release changed')
            with closing(sqlite3.connect(path.as_uri()+('?mode=rw' if writing else '?mode=ro'),
                                        uri=True,isolation_level=None,timeout=2)) as db:
                db.execute('PRAGMA foreign_keys=ON')
                if not writing:
                    db.execute('PRAGMA query_only=ON')
                if action=='clear_commit':
                    db.execute('PRAGMA secure_delete=ON')
                    deadline=time.monotonic()+12
                    db.set_progress_handler(lambda:time.monotonic()>=deadline,1000)
                if action in ('graph_node_preview','graph_node_remove'):
                    deadline=time.monotonic()+3
                    db.set_progress_handler(lambda:time.monotonic()>=deadline,1000)
                db.execute('BEGIN IMMEDIATE' if writing else 'BEGIN')
                try:
                    if identity()!=expected or exact_database(path)!=before:
                        raise Conflict('Queue database changed')
                    owner_identity=authorize(db) if authorize is not None else None
                    if action=='sessions_prepare':
                        result=sessions.status(db,stage=stage,fresh_only=fresh_only)
                    elif action=='sessions_set':
                        result=sessions.update(db,stage=stage,fresh_only=fresh_only,**args)
                    elif action in ('policy_prepare','policy_set'):
                        from . import queue_processing_policy as policy
                        run=policy.describe if action=='policy_prepare' else policy.update
                        result=run(db,stage=stage,baseline=baseline,fresh_only=fresh_only,**args)
                    elif action in ('parallelism_prepare','parallelism_set'):
                        from .queue_parallelism import read_limits, set_limits, validate_limits, MAXIMUMS
                        state=(read_limits(db) if action=='parallelism_prepare' else set_limits(
                            db, limits=validate_limits(args['limits']),
                            expected_revision=args['expected_revision']))
                        result={'stage':stage,'revision':state.pop('revision'),'limits':state,
                                'maximums':MAXIMUMS}
                    elif action=='pause_prepare':
                        from .processing_control import read_control
                        paused,revision=read_control(db)
                        result={'stage':stage,'paused':paused,'revision':revision}
                    elif action=='pause_set':
                        from .processing_control import set_control
                        paused,revision=set_control(db,**args)
                        result={'stage':stage,'paused':paused,'revision':revision}
                    elif action=='clear_prepare':
                        result=database_clear.describe(db,stage=stage,binding=[before,expected])
                    elif action=='clear_commit':
                        result=database_clear.clear(db,stage=stage,binding=[before,expected],**args)
                    elif action in ('graph_node_preview','graph_node_remove'):
                        from . import graph_node_removal as nodes
                        db.row_factory=sqlite3.Row
                        operation=nodes.preview if action=='graph_node_preview' else nodes.remove
                        result=operation(db,stage=stage,binding=[before,expected],**args)
                    elif action=='graph_node_correct':
                        from .graph_node_removal import _read_model
                        from .thought_corrections import record
                        from .queue_pause_proof import ProofRejected
                        if type(owner_identity) is not str or not owner_identity or 'authorized_actor' in args:
                            raise ProofRejected()
                        db.row_factory=sqlite3.Row
                        result=record(_read_model(db),authorized_actor=owner_identity,**args)
                    elif action in ('graph_node_signed_correct','graph_node_correction_prepare'):
                        from .graph_node_removal import _read_model
                        from .correction_entitlement import require_correction_scope, source_card_scope
                        from .queue_pause_proof import ProofRejected, ProvenOwner
                        from .thought_corrections import PATH, PREPARE_PATH, record, select
                        from hashlib import sha256
                        import json
                        prepare=action=='graph_node_correction_prepare'
                        if (type(owner_identity) is not ProvenOwner or owner_identity.path!=(PREPARE_PATH if prepare else PATH)
                                or owner_identity.body_sha256 is None):
                            raise ProofRejected()
                        db.row_factory=sqlite3.Row
                        thoughts=_read_model(db)
                        card=thoughts.get(args['thought_id'])
                        if card is None or card.id!=args['thought_id']:
                            raise ProofRejected()
                        scope=source_card_scope(thoughts,db,thought_id=card.id,expected_version=card.version)
                        require_correction_scope(correction_entitlement,proof=owner_identity,
                                                 bound_lane=stage,requested_scope=scope if prepare else args['scope'],
                                                 target_scope=scope)
                        latest=select(db,card.id,card.version)
                        correction=latest['correction_revision'] if latest else 0
                        binding=sha256(json.dumps([stage,before,expected,database_clear.revision(db),
                            scope,card.id,card.version,correction],separators=(',',':')).encode()).hexdigest()[:32]
                        if prepare:
                            result=dict(stage=stage,thought_id=card.id,thought_version=card.version,scope=scope,
                                        correction_revision=correction,revision=binding)
                        else:
                            if (args['expected_revision']!=binding or args['thought_version']!=card.version
                                    or args['expected_correction_revision']!=correction):
                                raise Conflict('Correction preparation is stale')
                            basis=dict(kind='signed_owner_correction',owner=owner_identity.owner,
                                       lane=stage,scope=scope,request_id=args['request_id'],
                                       thought_id=args['thought_id'],thought_version=args['thought_version'],
                                       body_sha256=owner_identity.body_sha256)
                            value=record(thoughts,thought_id=args['thought_id'],expected_version=args['thought_version'],
                                         expected_correction_revision=args['expected_correction_revision'],
                                         request_id=args['request_id'],authorized_actor=owner_identity.owner,
                                         signed_basis=basis,changes=args['changes'])
                            from .correction_refresh_commit import stage_supported_owner_correction
                            stage_supported_owner_correction(thoughts,db,card.id,card.version,
                                value['correction_revision'],entitlement=correction_entitlement,
                                queue_selector=correction_queue_selector(db) if correction_queue_selector else None)
                            result=dict(stage=stage,thought_id=args['thought_id'],thought_version=args['thought_version'],
                                        correction_revision=value['correction_revision'])
                    elif action in ('batch_retry_prepare','batch_retry_commit'):
                        from . import capture_batch_recovery as recovery
                        chosen=recovery.prepare if action=='batch_retry_prepare' else recovery.commit
                        result=chosen(db,stage=stage,binding=[before,expected],**args)
                    elif action=='item_remove':
                        result=items.remove(db,stage=stage,**args,
                            now=datetime.now(timezone.utc).isoformat(timespec='microseconds'))
                    elif action=='item_preview':
                        result=items.source_preview(db,stage=stage,**args)
                    else:
                        raise ValueError('Unknown queue action')
                    if identity()!=expected or exact_database(path)!=before:
                        raise Conflict('Queue database changed')
                    if writing:
                        db.commit()
                    if action=='clear_commit':
                        db.set_progress_handler(None,0)
                        # Best effort truncation; the reset is already durable,
                        # and the response may not misrepresent a WAL reader as rollback.
                        try:
                            db.execute('PRAGMA busy_timeout=0')
                            db.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()
                        except sqlite3.Error:
                            pass
                    return result
                finally:
                    if action=='clear_commit':
                        db.set_progress_handler(None,0)
                    db.rollback()
    return perform
