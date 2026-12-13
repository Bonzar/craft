-- Disposable evaluator, installed after pg74_scoped_update_transaction.sql.
BEGIN;
SET LOCAL ROLE pg72_setup_test;
CREATE FUNCTION pg72_data_test.dispatch_scoped_update(
 operation text, profile text, wanted_session text, wanted_scope text,
 batch_key text DEFAULT NULL, receipt_sha text DEFAULT NULL, owner_token text DEFAULT NULL,
 prior_wire text DEFAULT NULL, card_wire text DEFAULT NULL, proofs jsonb DEFAULT NULL
)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE gate record; source_row record; claimed record; reclaim boolean;
BEGIN
 IF current_database()<>'assertion_pg73_sol_fixture' OR inet_server_addr() IS NOT NULL
    OR NOT EXISTS(SELECT FROM pg72_data_test.memory_base_pg_contract WHERE singleton=1 AND stage='test')
 THEN RETURN NULL; END IF;
 IF operation='next' THEN
   SELECT a.batch_id,a.head_id,a.receipt_sha256 INTO gate
   FROM pg72_data_test.qa_scoped_update_admissions a
   JOIN pg72_data_test.memory_capture_batches b USING(batch_id)
   JOIN pg72_data_test.memory_capture_batch_members m USING(batch_id)
   JOIN pg72_data_test.memory_capture_jobs j USING(event_id)
   JOIN pg72_data_test.memory_private_capture_admissions src USING(batch_id)
   WHERE a.login=session_user AND a.profile_digest=profile
     AND (a.session_id,a.scope)=(wanted_session,wanted_scope)
     AND a.expires_at>clock_timestamp() AND m.ordinal=0
     AND ((b.state='pending' AND j.status='waiting_origin')
       OR (b.state='dispatching' AND j.status='running'
           AND j.lease_until::timestamptz<=clock_timestamp() AND j.extracted_ids='[]'))
   ORDER BY src.delivery_seq,a.batch_id LIMIT 1;
   IF NOT FOUND THEN RETURN NULL; END IF;
   RETURN to_jsonb(gate);
 END IF;

 SELECT * INTO gate FROM pg72_data_test.qa_scoped_update_admissions a
 WHERE a.batch_id=batch_key AND a.profile_digest=profile AND a.login=session_user
  AND (a.session_id,a.scope)=(wanted_session,wanted_scope)
  AND a.expires_at>clock_timestamp() AND a.receipt_sha256=receipt_sha FOR UPDATE;
 IF NOT FOUND THEN RETURN NULL; END IF;
 SELECT * INTO source_row FROM pg72_data_test.qa_update_source_receipt(batch_key,wanted_session,wanted_scope);
 IF NOT FOUND OR source_row.receipt_sha256 IS DISTINCT FROM receipt_sha THEN RETURN NULL; END IF;

 IF operation='publish' THEN
   RETURN to_jsonb(pg72_data_test.qa_publish_scoped_update(profile,batch_key,wanted_session,wanted_scope,
                         receipt_sha,owner_token,prior_wire,card_wire,proofs));
 ELSIF operation='refresh' THEN
   SELECT * INTO claimed FROM pg72_data_test.refresh_current_update(batch_key,gate.head_id,owner_token,prior_wire);
   IF NOT FOUND THEN RETURN NULL; END IF;
   RETURN to_jsonb(claimed);
 ELSIF operation<>'claim' OR operation IS NULL THEN
   RETURN NULL;
 END IF;

 -- Do not change a held row unless the existing scoped head fence passes.
 SELECT * INTO claimed FROM pg72_data_test.freeze_current_update(batch_key,gate.head_id);
 IF NOT FOUND OR claimed.event->>'id' IS DISTINCT FROM source_row.event_id THEN RETURN NULL; END IF;
 SELECT EXISTS(SELECT FROM pg72_data_test.memory_capture_batches
               WHERE batch_id=batch_key AND state='dispatching') INTO reclaim;
 IF reclaim THEN
   PERFORM 1 FROM pg72_data_test.memory_capture_slots WHERE batch_id=batch_key FOR UPDATE SKIP LOCKED;
   IF NOT FOUND THEN RETURN NULL; END IF;
   PERFORM 1 FROM pg72_data_test.memory_capture_batches
    WHERE batch_id=batch_key AND state='dispatching' FOR UPDATE SKIP LOCKED;
   IF NOT FOUND THEN RETURN NULL; END IF;
   UPDATE pg72_data_test.memory_capture_jobs j SET status='waiting_origin',lease_token=NULL,lease_until=NULL
    WHERE j.event_id=source_row.event_id AND j.status='running' AND j.phase='extract'
      AND j.lease_token IS NOT NULL AND j.lease_until::timestamptz<=clock_timestamp() AND j.extracted_ids='[]';
   IF NOT FOUND THEN RETURN NULL; END IF;
   UPDATE pg72_data_test.memory_capture_batches SET state='pending' WHERE batch_id=batch_key;
   UPDATE pg72_data_test.memory_capture_slots SET batch_id=NULL WHERE batch_id=batch_key;
 END IF;
 UPDATE pg72_data_test.memory_capture_jobs j SET status='waiting_model'
 WHERE j.event_id=source_row.event_id AND j.status='waiting_origin' AND j.phase='extract'
   AND (reclaim OR j.attempts=0) AND j.lease_token IS NULL AND j.lease_until IS NULL AND j.extracted_ids='[]';
 IF NOT FOUND THEN RAISE SQLSTATE 'PZ076'; END IF;
 SELECT * INTO claimed FROM pg72_data_test.claim_current_update(batch_key,gate.head_id);
 IF NOT FOUND OR claimed.event->>'id' IS DISTINCT FROM source_row.event_id
    OR gate.expires_at<=clock_timestamp()
 THEN RAISE SQLSTATE 'PZ076'; END IF;
 RETURN to_jsonb(claimed);
EXCEPTION WHEN SQLSTATE 'PZ076' THEN RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION pg72_data_test.dispatch_scoped_update(text,text,text,text,text,text,text,text,text,jsonb) FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION pg72_data_test.qa_publish_scoped_update(text,text,text,text,text,text,text,text,jsonb) FROM pg74_scoped_worker_fixture_test;
GRANT EXECUTE ON FUNCTION pg72_data_test.dispatch_scoped_update(text,text,text,text,text,text,text,text,text,jsonb)
 TO pg74_scoped_worker_fixture_test;
COMMIT;
